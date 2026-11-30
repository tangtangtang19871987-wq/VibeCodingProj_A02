"""Symbolic expressions: a strict grammar, a canonical tree, dimensional analysis and a bridge to SymPy.

Knowledge in LithoKB's computation layer is stored as *expressions*, never as code and never as free text:

    R = k1 * lambda / NA                 a law (equation)
    DOF = k2 * lambda / NA^2
    F = sum(w * EPE^2) + reg * Rm(m)     sum() is a linear, monotone aggregate over evaluation points
    I = Image(mask, source)              an operator application (dataflow: I depends on mask and source)
    spacing >= 40                        a constraint (units are attached by the object, not the text)

The grammar is deliberately small (numbers, names, + - * / ^, parentheses, a whitelist of functions, declared
operators, one relation). There is no implicit multiplication and no `eval`: text an LLM writes is parsed into a
tree, and anything outside the grammar is rejected with a precise message the model can correct. The tree is
the canonical form: it prints back to one canonical text, its dimension is computed from the registry's
quantity kinds (a law whose two sides have different dimensions is rejected), and it converts to SymPy for
algebra (solve, differentiate, simplify, sign analysis) only when computation is asked for — SymPy is imported
lazily.
"""
from __future__ import annotations

import re
from fractions import Fraction

# ---------------------------------------------------------------------------------------------- tokens / normalisation

GREEK = {"λ": "lambda", "θ": "theta", "σ": "sigma", "α": "alpha", "β": "beta",
         "γ": "gamma", "δ": "delta", "Δ": "Delta", "ε": "epsilon", "μ": "mu",
         "φ": "phi", "ϕ": "phi", "ψ": "psi", "ω": "omega", "τ": "tau", "η": "eta",
         "κ": "kappa", "ρ": "rho", "ν": "nu", "π": "pi", "Ω": "Omega", "Σ": "Sigma"}
_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SUP = {"²": "^2", "³": "^3", "¹": "^1", "⁴": "^4"}
_OPS = {"·": "*", "×": "*", "∙": "*", "⋅": "*", "−": "-", "≤": "<=", "≥": ">=",
        "≠": "!=", "–": "-"}

BUILTINS = {"sqrt", "exp", "log", "ln", "sin", "cos", "tan", "asin", "acos", "atan", "abs", "sigmoid", "sum",
            "min", "max"}
# functions that require a dimensionless argument and return a dimensionless value
_DIMLESS_FUNCS = {"exp", "log", "ln", "sin", "cos", "tan", "asin", "acos", "atan", "sigmoid"}
RELOPS = ("==", "<=", ">=", "!=", "=", "<", ">")

_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(==|<=|>=|!=|[-+*/^()=<>,]))")


class ExprError(ValueError):
    """Text outside the grammar, an unknown name or a dimension mismatch; the message says exactly what."""


def normalize(text: str) -> str:
    """Typographic forms → grammar: Greek letters → names, subscript digits (k₁ → k1), superscripts
    (NA² → NA^2), middle dots and minus signs."""
    s = (text or "").strip()
    for k, v in _OPS.items():
        s = s.replace(k, v)
    for k, v in _SUP.items():
        s = s.replace(k, v)
    s = s.translate(_SUB)
    out = []
    for ch in s:
        g = GREEK.get(ch)
        if g:
            # glue to a preceding identifier character with "_" so "NAλ" cannot happen silently
            out.append(("_" if out and (out[-1][-1:].isalnum()) else "") + g)
        else:
            out.append(ch)
    return "".join(out)


def tokenize(text: str) -> list[tuple[str, str]]:
    s, pos, out = normalize(text), 0, []
    while pos < len(s):
        if s[pos:].strip() == "":
            break
        m = _TOKEN.match(s, pos)
        if not m or m.end() == pos:
            raise ExprError(f"unexpected character {s[pos:pos + 1]!r} at position {pos} in {s!r}")
        num, name, op = m.groups()
        out.append(("num", num) if num else ("name", name) if name else ("op", op))
        pos = m.end()
    return out


# ---------------------------------------------------------------------------------------------- parser → tree
# tree nodes (tuples, hashable, JSON-friendly via to_json):
#   ("num", "13.5")  ("sym", "NA")  ("call", "Image", (args…))  ("neg", x)
#   ("add", (terms…))  ("mul", (factors…))  ("div", a, b)  ("pow", a, b)  ("rel", op, lhs, rhs)

class _Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else ("end", "")

    def take(self, kind=None, val=None):
        tok = self.peek()
        if (kind and tok[0] != kind) or (val and tok[1] != val):
            raise ExprError(f"expected {val or kind}, found {tok[1] or 'end of text'!r}")
        self.i += 1
        return tok

    def statement(self):
        lhs = self.expr()
        tok = self.peek()
        if tok[0] == "op" and tok[1] in RELOPS:
            self.i += 1
            rhs = self.expr()
            op = "==" if tok[1] in ("=", "==") else tok[1]
            node = ("rel", op, lhs, rhs)
        else:
            node = lhs
        if self.peek()[0] != "end":
            raise ExprError(f"unexpected {self.peek()[1]!r} (implicit multiplication is not allowed: write a*b)")
        return node

    def expr(self):
        terms = [self.term()]
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            t = self.term()
            terms.append(t if op == "+" else ("neg", t))
        return terms[0] if len(terms) == 1 else ("add", tuple(terms))

    def term(self):
        node = self.unary()
        factors = [node]
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            rhs = self.unary()
            if op == "*":
                factors.append(rhs)
            else:
                cur = factors[0] if len(factors) == 1 else ("mul", tuple(factors))
                factors = [("div", cur, rhs)]
        return factors[0] if len(factors) == 1 else ("mul", tuple(factors))

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return ("neg", self.unary())
        if self.peek() == ("op", "+"):
            self.take()
            return self.unary()
        return self.power()

    def power(self):
        base = self.atom()
        if self.peek() == ("op", "^"):
            self.take()
            return ("pow", base, self.unary())
        return base

    def atom(self):
        kind, val = self.peek()
        if kind == "num":
            self.take()
            return ("num", val)
        if kind == "name":
            self.take()
            if self.peek() == ("op", "("):
                self.take()
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self.expr())
                    while self.peek() == ("op", ","):
                        self.take()
                        args.append(self.expr())
                self.take("op", ")")
                return ("call", val, tuple(args))
            return ("sym", val)
        if (kind, val) == ("op", "("):
            self.take()
            e = self.expr()
            self.take("op", ")")
            return e
        raise ExprError(f"unexpected {val or 'end of text'!r}")


def parse(text: str):
    toks = tokenize(text)
    if not toks:
        raise ExprError("empty expression")
    return _Parser(toks).statement()


# ---------------------------------------------------------------------------------------------- canonical text

_PREC = {"rel": 0, "add": 1, "neg": 2, "mul": 3, "div": 3, "pow": 5}


def text(node, parent: int = 0) -> str:
    k = node[0]
    if k == "num":
        return node[1]
    if k == "sym":
        return node[1]
    if k == "call":
        return f"{node[1]}(" + ", ".join(text(a) for a in node[2]) + ")"
    if k == "rel":
        return f"{text(node[2])} {'=' if node[1] == '==' else node[1]} {text(node[3])}"
    p = _PREC[k]
    if k == "add":
        s = text(node[1][0], p)
        for t in node[1][1:]:
            s += f" - {text(t[1], p + 1)}" if t[0] == "neg" else f" + {text(t, p)}"
    elif k == "neg":
        s = "-" + text(node[1], p + 1)
    elif k == "mul":
        s = " * ".join(text(f, p) for f in node[1])
    elif k == "div":
        s = f"{text(node[1], p)} / {text(node[2], p + 1)}"
    else:  # pow
        s = f"{text(node[1], p + 1)}^{text(node[2], p + 1)}"
    return f"({s})" if p < parent or (k == "neg" and parent > _PREC["add"]) else s


def symbols(node) -> list[str]:
    out = []

    def walk(n):
        if n[0] == "sym":
            out.append(n[1])
        elif n[0] == "call":
            for a in n[2]:
                walk(a)
        elif n[0] in ("add", "mul"):
            for a in n[1]:
                walk(a)
        elif n[0] == "neg":
            walk(n[1])
        elif n[0] in ("div", "pow"):
            walk(n[1]), walk(n[2])
        elif n[0] == "rel":
            walk(n[2]), walk(n[3])
    walk(node)
    return list(dict.fromkeys(out))


def calls(node) -> list[str]:
    out = []

    def walk(n):
        if n[0] == "call":
            out.append(n[1])
            for a in n[2]:
                walk(a)
        elif n[0] in ("add", "mul"):
            for a in n[1]:
                walk(a)
        elif n[0] == "neg":
            walk(n[1])
        elif n[0] in ("div", "pow"):
            walk(n[1]), walk(n[2])
        elif n[0] == "rel":
            walk(n[2]), walk(n[3])
    walk(node)
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------------------------- dimensions

class Dim:
    """A physical dimension as rational exponents of base dimensions (L length, T time, M mass, E energy,
    I relative intensity). `Dim.ANY` is an unknown dimension (a generic symbol): it unifies with anything and
    makes a check *partial* instead of passing silently."""
    __slots__ = ("e", "any")

    def __init__(self, e=None, any_=False):
        self.e = {k: Fraction(v) for k, v in (e or {}).items() if v}
        self.any = any_

    @staticmethod
    def parse(s: str) -> "Dim":
        """'1' dimensionless, 'L', 'L^2', 'E/L^2', 'T^-1', '*' unknown."""
        s = (s or "1").replace(" ", "")
        if s == "*":
            return Dim(any_=True)
        if s == "1":
            return Dim()
        e, sign = {}, 1
        for part in re.findall(r"[*/]?[A-Z](?:\^-?\d+(?:/\d+)?)?", s):
            if part[0] in "*/":
                sign = -1 if part[0] == "/" else 1
                part = part[1:]
            b, _, p = part.partition("^")
            e[b] = e.get(b, 0) + sign * Fraction(p or 1)
        return Dim(e)

    def __mul__(self, o):
        if self.any or o.any:
            return Dim(any_=True)
        e = dict(self.e)
        for k, v in o.e.items():
            e[k] = e.get(k, 0) + v
        return Dim(e)

    def __truediv__(self, o):
        return self * o ** -1

    def __pow__(self, p):
        if self.any:
            return Dim(any_=True)
        return Dim({k: v * Fraction(p) for k, v in self.e.items()})

    def __eq__(self, o):
        return isinstance(o, Dim) and not self.any and not o.any and self.e == o.e

    def __hash__(self):
        return hash(tuple(sorted(self.e.items())))

    @property
    def dimensionless(self):
        return not self.any and not self.e

    def __str__(self):
        if self.any:
            return "*"
        if not self.e:
            return "1"
        return "·".join(f"{k}" + (f"^{v}" if v != 1 else "") for k, v in sorted(self.e.items()))


def dimension(node, dim_of, op_sig=None, notes=None):
    """Dimension of an expression tree. `dim_of(name) -> Dim`; `op_sig(name) -> (input Dims, output Dim)` for
    declared operators. Raises ExprError on an inconsistency; appends to `notes` where a check was only partial
    (an unknown dimension took part)."""
    notes = notes if notes is not None else []
    k = node[0]
    if k == "num":
        return Dim()
    if k == "sym":
        return dim_of(node[1])
    if k == "neg":
        return dimension(node[1], dim_of, op_sig, notes)
    if k == "add":
        ds = [dimension(t, dim_of, op_sig, notes) for t in node[1]]
        known = [d for d in ds if not d.any]
        for d in known[1:]:
            if d != known[0]:
                raise ExprError(f"terms of a sum have different dimensions: {known[0]} vs {d} in {text(node)!r}")
        if len(known) < len(ds):
            notes.append(f"sum with a term of unknown dimension: {text(node)}")
        return known[0] if known else Dim(any_=True)
    if k == "mul":
        d = Dim()
        for f in node[1]:
            d = d * dimension(f, dim_of, op_sig, notes)
        return d
    if k == "div":
        return dimension(node[1], dim_of, op_sig, notes) / dimension(node[2], dim_of, op_sig, notes)
    if k == "pow":
        b = dimension(node[1], dim_of, op_sig, notes)
        ed = dimension(node[2], dim_of, op_sig, notes)
        if not ed.dimensionless and not ed.any:
            raise ExprError(f"an exponent must be dimensionless: {text(node)!r}")
        if b.dimensionless:
            return b
        if node[2][0] == "num" or (node[2][0] == "neg" and node[2][1][0] == "num"):
            v = Fraction(node[2][1]) if node[2][0] == "num" else -Fraction(node[2][1][1])
            return b ** v
        if node[2][0] == "div" and all(x[0] == "num" for x in node[2][1:]):
            return b ** (Fraction(node[2][1][1]) / Fraction(node[2][2][1]))
        raise ExprError(f"a dimensional quantity can only be raised to a numeric power: {text(node)!r}")
    if k == "call":
        f, args = node[1], node[2]
        ds = [dimension(a, dim_of, op_sig, notes) for a in args]
        if f in _DIMLESS_FUNCS:
            for d, a in zip(ds, args):
                if not d.dimensionless and not d.any:
                    raise ExprError(f"{f}() needs a dimensionless argument, {text(a)!r} has dimension {d}")
            return Dim()
        if f == "sqrt":
            return ds[0] ** Fraction(1, 2) if ds else Dim()
        if f in ("abs", "sum"):
            return ds[0] if ds else Dim()
        if f in ("min", "max"):
            known = [d for d in ds if not d.any]
            if any(d != known[0] for d in known[1:]):
                raise ExprError(f"{f}() arguments have different dimensions in {text(node)!r}")
            return known[0] if known else Dim(any_=True)
        sig = op_sig(f) if op_sig else None
        if sig is None:
            raise ExprError(f"unknown function or operator {f!r} (declare it in the registry)")
        ins, out = sig
        if len(ins) != len(args):
            raise ExprError(f"operator {f} takes {len(ins)} argument(s), got {len(args)}")
        for want, got, a in zip(ins, ds, args):
            if not want.any and not got.any and want != got:
                raise ExprError(f"argument {text(a)!r} of {f} has dimension {got}, expected {want}")
            if want.any or got.any:
                notes.append(f"operator {f}: argument {text(a)} not dimension-checked")
        return out
    if k == "rel":
        a = dimension(node[2], dim_of, op_sig, notes)
        b = dimension(node[3], dim_of, op_sig, notes)
        if a.any or b.any:
            notes.append(f"relation with a side of unknown dimension: {text(node)}")
        elif a != b:
            raise ExprError(f"the two sides have different dimensions: {a} vs {b} in {text(node)!r}")
        return a if not a.any else b
    raise ExprError(f"unknown node {k}")


# ---------------------------------------------------------------------------------------------- SymPy bridge

_SP = None


def sp():
    """SymPy, imported on first use (about a second on a cold start; nothing else pays for it)."""
    global _SP
    if _SP is None:
        import sympy
        _SP = sympy
    return _SP


_AGG = None


def _agg():
    """sum(u): a linear, monotone aggregate over evaluation points. d sum(u)/du = 1, so the chain rule passes
    through it; its sign follows its argument's."""
    global _AGG
    if _AGG is None:
        S = sp()

        class Agg(S.Function):
            nargs = 1

            def fdiff(self, argindex=1):
                return S.Integer(1)

            def _eval_is_nonnegative(self):
                return self.args[0].is_nonnegative

            def _eval_is_positive(self):
                return self.args[0].is_positive

        Agg.__name__ = "sum"
        _AGG = Agg
    return _AGG


def to_sympy(node, sym, fn=None):
    """Tree → SymPy. `sym(name) -> sympy.Symbol` (with assumptions); `fn(name) -> sympy Function` for operators."""
    S = sp()
    k = node[0]
    if k == "num":
        return S.Rational(node[1]) if re.fullmatch(r"\d+(\.\d+)?", node[1]) else S.Float(node[1])
    if k == "sym":
        return sym(node[1])
    if k == "neg":
        return -to_sympy(node[1], sym, fn)
    if k == "add":
        return S.Add(*[to_sympy(t, sym, fn) for t in node[1]])
    if k == "mul":
        return S.Mul(*[to_sympy(t, sym, fn) for t in node[1]])
    if k == "div":
        return to_sympy(node[1], sym, fn) / to_sympy(node[2], sym, fn)
    if k == "pow":
        return to_sympy(node[1], sym, fn) ** to_sympy(node[2], sym, fn)
    if k == "call":
        f, args = node[1], [to_sympy(a, sym, fn) for a in node[2]]
        table = {"sqrt": S.sqrt, "exp": S.exp, "log": S.log, "ln": S.log, "sin": S.sin, "cos": S.cos, "tan": S.tan,
                 "asin": S.asin, "acos": S.acos, "atan": S.atan, "abs": S.Abs, "min": S.Min, "max": S.Max}
        if f in table:
            return table[f](*args)
        if f == "sigmoid":
            return 1 / (1 + S.exp(-args[0]))
        if f == "sum":
            return _agg()(args[0])
        return (fn(f) if fn else S.Function(f))(*args)
    if k == "rel":
        a, b = to_sympy(node[2], sym, fn), to_sympy(node[3], sym, fn)
        return {"==": S.Eq, "<=": S.Le, ">=": S.Ge, "<": S.Lt, ">": S.Gt, "!=": S.Ne}[node[1]](a, b, evaluate=False)
    raise ExprError(f"unknown node {k}")


def to_json(node):
    return [node[0]] + [to_json(x) if isinstance(x, tuple) and x and isinstance(x[0], str) and x[0] in _KINDS
                        else [to_json(y) for y in x] if isinstance(x, tuple) else x for x in node[1:]]


_KINDS = {"num", "sym", "call", "neg", "add", "mul", "div", "pow", "rel"}

__all__ = ["ExprError", "Dim", "parse", "text", "symbols", "calls", "dimension", "normalize", "to_sympy", "sp",
           "BUILTINS", "GREEK"]
