"""A small Wolfram-style query language over computable knowledge: the query is itself an expression.

    Evaluate[R, {NA -> 0.55, k1 -> 0.3}, {technology -> EUV}]   value of R, with every step and source
    Ratio[DOF, {NA -> 0.55}, {NA -> 0.33}]   DOF(a) / DOF(b); unbound symbols cancel symbolically
    Solve[NA]                         every approved law rearranged for NA
    D[DOF, NA]                        sensitivity: dDOF/dNA, sign, elasticity (through chained laws)
    Chain[F, m]                       chain rule along the dataflow from m to F
    TradeOffs[]  /  TradeOffs[NA]     computed trade-offs (optionally those that go through NA), with proofs
    Explain["trade_off(DOF, R, lambda)"]   proof tree of a fact
    Check[{spacing -> 35 nm}, {technology -> EUV}]   constraints: satisfied / violated / unknown
    Consistency[]                     stated effects vs effects computed from laws
    Pending[]                         conclusions that would follow if one more fact were known
    Laws[NA]  /  Symbols[]            what is known
    Why["trade_off(R, DOF, NA)"]      the dependency graph upstream of a node, down to source quotes (+ Mermaid)
    Impact[law-1c1e4e9c13] / Impact[NA]   everything that rests on an object or a symbol
    Stale[]                           truth maintenance: objects verified against an older source version

Names may be registry symbols or their aliases (Chinese or English): Evaluate[<Chinese name of resolution>, {...}] works.
"""
from __future__ import annotations

import re

from .engine import Engine, KCError

_TOK = re.compile(r'\s*(?:(->)|("(?:[^"\\]|\\.)*")|([\[\]{},])|(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)|([^\s\[\]{},"]+))')


def _lex(s):
    out, pos = [], 0
    while pos < len(s):
        if not s[pos:].strip():
            break
        m = _TOK.match(s, pos)
        if not m or m.end() == pos:
            raise KCError(f"cannot read the query at {s[pos:pos + 10]!r}")
        arrow, string, punct, num, word = m.groups()
        out.append(("->", "->") if arrow else ("str", string[1:-1]) if string else ("p", punct) if punct
                   else ("num", num) if num else ("w", word))
        pos = m.end()
    return out


class _P:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k: int = 0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else ("end", "")

    def take(self, v=None):
        tok = self.peek()
        if v and tok[1] != v:
            raise KCError(f"expected {v!r}, found {tok[1] or 'end'!r}")
        self.i += 1
        return tok

    def value(self):
        k, v = self.peek()
        if (k, v) == ("p", "{"):
            self.take()
            items = []
            while self.peek() != ("p", "}"):
                items.append(self.value())
                if self.peek() == ("p", ","):
                    self.take()
            self.take("}")
            if items and all(isinstance(x, tuple) and x[0] == "rule" for x in items):
                return {x[1]: x[2] for x in items}
            return items
        if k == "num":
            self.take()
            unit = []
            while self.peek()[0] in ("w", "num") and self.peek()[1] != "->":  # "13.5 nm", "0.55 1" (unit 1)
                if self.peek()[0] == "w" and self.peek(1)[0] == "->":
                    break
                unit.append(self.take()[1])
            return [float(v), " ".join(unit)] if unit else float(v)
        if k == "str":
            self.take()
            return v
        if k == "w":
            self.take()
            if self.peek() == ("p", "["):
                self.take()
                args = []
                while self.peek() != ("p", "]"):
                    args.append(self.value())
                    if self.peek() == ("p", ","):
                        self.take()
                self.take("]")
                return ("call", v, args)
            if self.peek()[0] == "->":
                self.take()
                return ("rule", v, self.value())
            words = [v]  # multi-word values: {technology -> High-NA EUV}
            while self.peek()[0] in ("w", "num") and self.peek(1)[0] != "->":
                words.append(self.take()[1])
            return " ".join(words)
        raise KCError(f"unexpected {v or 'end of query'!r}")


def parse(q: str):
    p = _P(_lex(q))
    v = p.value()
    if p.peek()[0] != "end":
        raise KCError(f"unexpected {p.peek()[1]!r} after the query")
    if not (isinstance(v, tuple) and v[0] == "call"):
        raise KCError("a query is Head[arguments], e.g. Evaluate[R, {NA -> 0.55, k1 -> 0.3}]")
    return v


HEADS = ("Evaluate", "Ratio", "Solve", "D", "Chain", "TradeOffs", "Explain", "Check", "Consistency", "Pending", "Laws", "Symbols",
         "Why", "Impact", "Stale", "Graph", "Bridges")


def run(engine: Engine, q: str) -> dict:
    _, head, args = parse(q)
    a = list(args) + [None] * 4

    def name(x):
        if not isinstance(x, str):
            raise KCError(f"{head}: expected a quantity name, got {x!r}")
        return x

    def split(bind, scope):
        """Bindings as the model writes them: scope keys inside the bindings move to the scope; values that are
        not numbers ("unchanged", a nested query) are ignored, so the symbol is left to laws and values."""
        bind, scope = dict(bind or {}), dict(scope or {})
        keys = set(engine.reg.data.get("scope_keys", {}))
        for k in list(bind):
            if engine.reg.scope_key(k) in keys and k not in engine.reg.symbols:
                scope[engine.reg.scope_key(k)] = bind.pop(k)
            elif isinstance(bind[k], (tuple, str)) and not re.match(r"^\s*-?\d", str(bind[k]) if isinstance(bind[k], str) else ""):
                bind.pop(k)
        return bind, scope

    if head == "Evaluate":
        b, sc = split(a[1], a[2])
        return {"head": head, **engine.evaluate(name(a[0]), b, sc)}
    if head == "Ratio":  # Ratio[Q, bindings A, bindings B, scope]; a scope inside A or B applies to that side
        b1, sc1 = split(a[1], a[3])
        b2, sc2 = split(a[2], a[3])
        return {"head": head, **engine.ratio(name(a[0]), b1, b2, sc1, sc2)}
    if head == "Solve":
        return {"head": head, "solutions": engine.solve(name(a[0]), a[1])}
    if head == "D":
        return {"head": head, **engine.sensitivity(name(a[0]), name(a[1]))}
    if head == "Chain":
        return {"head": head, **engine.chain(name(a[0]), name(a[1]))}
    if head in ("TradeOffs", "Pending", "Consistency"):
        if head == "Consistency":
            return {"head": head, **engine.consistency()}
        r = engine.reason()
        if head == "Pending":
            return {"head": head, "pending": r["pending"], "blocked": r["blocked"], "conflicts": r["conflicts"]}
        t = r["tradeoffs"]
        if a[0]:
            via = engine.reg.resolve(a[0]) or a[0]
            t = [x for x in t if via in x["args"]]
        return {"head": head, "tradeoffs": t, "blocked": [b for b in r["blocked"] if b["rule"] == "trade-off"],
                "conflicts": r["conflicts"]}
    if head == "Explain":
        return {"head": head, "proof": engine.explain(name(a[0]))}
    if head == "Check":
        return {"head": head, "results": engine.check(a[0] or {}, a[1] or {}),
                "conflicts": engine.constraint_conflicts()}
    if head == "Bridges":
        from . import ir
        return {"head": head, "bridges": ir.bridges(list(engine.objects.values()))}
    if head in ("Why", "Impact", "Stale", "Graph"):
        from . import ir
        g = ir.build(engine.kb, engine=engine)
        if head == "Stale":
            return {"head": head, **ir.stale(engine.kb, g)}
        ref = str(a[0] or "")
        nid = g.resolve(ref) or g.resolve(engine.reg.resolve(ref) or "")
        if nid is None:
            raise KCError(f"{head}: no node {ref!r} (an object id, a symbol, or a fact such as trade_off(R, DOF, NA))")
        if head == "Why":
            return {"head": head, "node": nid, "tree": g.why(nid), "mermaid": g.mermaid(nid)}
        if head == "Impact":
            return {"head": head, "node": nid, "impact": g.impact(nid)}
        return {"head": head, "node": nid, "mermaid": g.mermaid(nid)}
    if head == "Laws":
        s = engine.reg.resolve(a[0]) if a[0] else None
        laws = [x for x in engine.laws if s is None or s == x["defines"] or s in x["inputs"]]
        return {"head": head, "laws": [{"id": x["id"], "law": x["canonical"], "scope": x.get("scope", {}),
                                        "evidence": [{k: e.get(k) for k in ("path", "lines", "quote")}
                                                     for e in x.get("evidence", [])][:2]} for x in laws]}
    if head == "Symbols":
        return {"head": head, "symbols": {k: {"kind": v["kind"], "label": v.get("label", ""),
                                              "aliases": v.get("aliases", [])} for k, v in engine.reg.symbols.items()}}
    raise KCError(f"unknown head {head!r}; one of {', '.join(HEADS)}")


__all__ = ["parse", "run", "HEADS"]
