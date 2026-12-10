"""The knowledge computation engine: computing *with* approved knowledge, every result with its derivation.

  evaluate(target, bindings)  numeric value of a quantity: finds laws that define it (or solves a law for it),
                              fills inputs from given bindings or approved values in a compatible scope, chains
                              laws (NA from n and theta, then R from NA), converts units, checks dimensions
  solve(target, law)          a law rearranged for any of its symbols (symbolic)
  sensitivity(y, x)           y expressed through x by substituting laws, ∂y/∂x, its sign under the kinds'
                              assumptions, and the elasticity (x/y)·∂y/∂x ("+10 % NA → −20 % DOF")
  chain(y, x)                 the chain rule along the dataflow from x to y (laws and operators): the structure
                              of a gradient, e.g. ∂F/∂m = ∂F/∂EPE · ∂EPE/∂Z · ∂Z/∂I · ∂I/∂m
  law_effects()               monotone effects *computed* from laws (sign of the partial derivative): knowledge
                              no source states in words, derived from the mathematics
  consistency()               stated effects (from text) against computed ones: agreement or contradiction
  reason()                    rules (core + approved) over stated and computed facts: trade-offs etc., with
                              proofs, pending conclusions ("would follow if …"), blocked ones, conflicts
  check(bindings)             constraints against a parameter set: satisfied / violated / unknown (3-valued)

Only approved objects take part unless `include_proposed` is set (a reviewer previewing what a proposal would
change). Nothing here calls a language model.
"""
from __future__ import annotations

import math
from collections import deque

from ..store import KB
from . import expr as X
from . import objects as O
from . import rules as RU
from .registry import Registry

DISPLAY_UNIT = {"L": "nm", "T": "s", "E/L^2": "mJ/cm2", "1": ""}


class KCError(ValueError):
    pass


class Engine:
    def __init__(self, kb: KB, include_proposed: bool = False, objects: list[dict] | None = None,
                 reg: Registry | None = None):
        self.kb = kb
        self.reg = reg or Registry.load(kb)
        st = ("approved", "proposed") if include_proposed else ("approved",)
        objs = objects if objects is not None else O.load_all(kb, st)
        self.objects = {o["id"]: o for o in objs}
        # vocabulary brought by included objects (approved ones are already in the registry)
        extra_s, extra_o = {}, {}
        for o in objs:
            extra_s.update({k: v for k, v in (o.get("new_symbols") or {}).items() if k not in self.reg.symbols})
            extra_o.update({k: v for k, v in (o.get("new_operators") or {}).items() if k not in self.reg.operators})
        if extra_s or extra_o:
            self.reg = self.reg.with_additions(extra_s, extra_o)
        self.laws = [o for o in objs if o["kind"] == "law"]
        self.values = [o for o in objs if o["kind"] == "value"]
        self.effects = [o for o in objs if o["kind"] == "effect"]
        self.constraints = [o for o in objs if o["kind"] == "constraint"]
        self.rule_objs = [o for o in objs if o["kind"] == "rule"]
        self._syms: dict = {}
        self._fns: dict = {}

    # ------------------------------------------------------------------ SymPy plumbing
    def sym(self, name):
        if name not in self._syms:
            S = X.sp()
            try:
                self._syms[name] = S.Symbol(name, **self.reg.assumptions(name))
            except X.ExprError:
                self._syms[name] = S.Symbol(name, real=True)
        return self._syms[name]

    def fn(self, name):
        if name not in self._fns:
            self._fns[name] = X.sp().Function(name)
        return self._fns[name]

    def sp_law(self, law):
        tree = X.parse(law["canonical"])
        return X.to_sympy(tree[2], self.sym, self.fn), X.to_sympy(tree[3], self.sym, self.fn)

    def sp_expr(self, text):
        return X.to_sympy(X.parse(text), self.sym, self.fn)

    def _unit_of(self, symbol):
        d = self.reg.dim_of(symbol)
        if d.any or d.dimensionless:
            return ""
        u = DISPLAY_UNIT.get(str(d).replace("·", "*"))
        if u:
            return u
        # any other dimension: the registry's SI unit for it (factor 1), e.g. A, V, W, F
        for name, (f, dim) in self.reg.data["units"].items():
            if float(f) == 1.0:
                try:
                    if X.Dim.parse(dim) == d:
                        return name
                except Exception:  # noqa: BLE001
                    continue
        return ""

    def _fmt(self, si, symbol):
        u = self._unit_of(symbol)
        f = self.reg.unit(u)[0] if u else 1.0
        v = si / f
        return {"value": float(f"{v:.6g}"), "unit": u}

    def _inp(self, bindings):
        """{symbol: number | [number, unit] | "13.5 nm"} → {symbol: SI float}, dimension-checked."""
        out = {}
        for k, v in (bindings or {}).items():
            name = k if k in self.reg.symbols else self.reg.resolve(k)
            if name is None:
                raise KCError(f"unknown symbol {k!r}")
            if isinstance(v, str):
                parts = v.strip().split(None, 1)
                v = [float(parts[0]), parts[1] if len(parts) > 1 else ""]
            if isinstance(v, (list, tuple)):
                num, unit = float(v[0]), (v[1] if len(v) > 1 else "")
            else:
                num, unit = float(v), ""
            f, ud = self.reg.unit(unit)
            sd = self.reg.dim_of(name)
            if not sd.any and ud != sd and not (unit == "" and sd.dimensionless):
                raise KCError(f"{name} has dimension {sd}; the unit {unit!r} has {ud}")
            if unit == "" and not sd.dimensionless and not sd.any:
                raise KCError(f"{name} needs a unit (dimension {sd})")
            out[name] = num * f
        return out

    # ------------------------------------------------------------------ evaluate
    def evaluate(self, target: str, bindings: dict | None = None, scope: dict | None = None, depth: int = 4) -> dict:
        target = target if target in self.reg.symbols else (self.reg.resolve(target) or target)
        if target not in self.reg.symbols:
            raise KCError(f"unknown quantity {target!r}")
        given = self._inp(bindings)
        steps, used = [], []
        # "what NA is needed for R = 10 nm": when a law links the target to what was given, solve it — do not
        # return the target's stored value (observed: the approved EUV NA = 0.33 was returned instead of 0.405)
        constrained = any(target in ([l_["defines"]] + l_["inputs"]) and (set([l_["defines"]] + l_["inputs"]) & set(given))
                          for l_ in self.laws)
        val = self._resolve(target, given, scope or {}, depth, steps, used, set(), skip_value=constrained)
        if val is None:
            missing = self._missing(target, given, scope or {})
            raise KCError(f"cannot compute {target}: no value for {', '.join(missing) or 'its inputs'} "
                          f"(give them as bindings, or approve values in a compatible scope)")
        out = {"target": target, **self._fmt(val, target), "si": val, "steps": steps,
               "used": list(dict.fromkeys(used)), "scope": scope or {}}
        # a computed value outside the quantity's plausible range is reported as infeasible, not as an answer
        # (observed: NA = 2.9 "needed" for R = 20 nm with ArF and k1 = 0.3)
        warn = self.range_warning(target, val)
        if warn:
            out["infeasible"] = warn
        return out

    def range_warning(self, symbol: str, si: float) -> str:
        spec = self.reg.symbols.get(symbol, {})
        kind = self.reg.data["kinds"].get(spec.get("kind"), {})
        rng = spec.get("range") or kind.get("range")
        if kind.get("positive") and si <= 0:
            return f"{symbol} must be positive; the computed value is {si:g}"
        if rng and not (float(rng[0]) <= si <= float(rng[1])):
            return f"{symbol} = {si:.4g} is outside its physical range {rng}: no such configuration exists"
        return ""

    def _value_obj(self, symbol, scope):
        """An approved value usable in `scope`: an unscoped value anywhere; a scoped value only when the query
        names a compatible scope that shares a key with it. Observed: with no scope given, the EUV value
        NA = 0.33 was used instead of computing NA from the n and theta the question gave."""
        scope = scope or {}
        for o in self.values:
            vs = o.get("scope") or {}
            if o["symbol"] != symbol:
                continue
            if not vs or (O.compatible(vs, scope) and set(vs) & set(scope)):
                return o
        return None

    def _resolve(self, target, given, scope, depth, steps, used, visiting, skip_value=False):
        if target in given:
            steps.append({"step": "given", "symbol": target, **self._fmt(given[target], target)})
            return given[target]
        vo = None if skip_value else self._value_obj(target, scope)
        if vo:
            used.append(vo["id"])
            steps.append({"step": "value", "symbol": target, "object": vo["id"], **self._fmt(vo["si"], target),
                          "scope": vo.get("scope", {})})
            return vo["si"]
        if depth <= 0 or target in visiting:
            return None
        visiting = visiting | {target}
        S = X.sp()
        for law in sorted(self.laws, key=lambda l: l["defines"] != target):
            if not O.compatible(law.get("scope"), scope) or law.get("operators"):
                continue
            lhs, rhs = self.sp_law(law)
            syms = {str(s) for s in (lhs - rhs).free_symbols}
            if target not in syms:
                continue
            if law["defines"] == target:
                expr = rhs
            else:
                sols = [s for s in S.solve(S.Eq(lhs, rhs), self.sym(target)) if s.is_real is not False]
                pos = [s for s in sols if s.is_positive] or sols
                if not pos:
                    continue
                expr = pos[0]
            vals, ok = {}, True
            sub_steps = []
            for s in sorted(syms - {target}):
                v = self._resolve(s, given, scope, depth - 1, sub_steps, used, visiting)
                if v is None:
                    ok = False
                    break
                vals[s] = v
            if not ok:
                continue
            num = expr.subs({self.sym(k): v for k, v in vals.items()})
            try:
                val = float(num.evalf())
            except (TypeError, ValueError):
                continue
            if math.isnan(val):
                continue
            steps.extend(sub_steps)
            used.append(law["id"])
            steps.append({"step": "law", "object": law["id"], "law": law["canonical"],
                          "solved": f"{target} = {S.sstr(expr)}", "symbol": target, **self._fmt(val, target)})
            return val
        return None

    def _missing(self, target, given, scope):
        out = []
        for law in self.laws:
            if target == law["defines"]:
                out += [s for s in law["inputs"] if s not in given and not self._value_obj(s, scope)]
        return list(dict.fromkeys(out))

    # ------------------------------------------------------------------ ratio (symbolic: unknowns cancel)
    def ratio(self, target: str, a: dict, b: dict, scope: dict | None = None, scope_b: dict | None = None) -> dict:
        """target(a) / target(b): the target composed down to base symbols, the two binding sets substituted;
        symbols that are not bound cancel where the law allows (DOF ratio for two NAs needs neither k2 nor
        lambda). Unbound symbols that do not cancel are filled from approved values in `scope`."""
        S_ = X.sp()
        target = target if target in self.reg.symbols else (self.reg.resolve(target) or target)
        ga, gb = self._inp(a), self._inp(b)
        sa, sb = dict(scope or {}), dict(scope_b if scope_b is not None else (scope or {}))
        if ga == gb and sa == sb:
            # observed: both sides identical after the model wrote the difference only as a scope → "1.0"
            raise KCError("the two sides of the ratio are identical: give each side its own values or scope")
        e = self.sym(target)
        path = []
        for _ in range(4):  # substitute defining laws until the bound symbols appear
            hit = False
            for s in list(e.free_symbols):
                if str(s) in ga or str(s) in gb:
                    continue
                for law in sorted(self.laws, key=lambda l_: (len(l_.get("scope") or {}), l_["id"])):
                    if law["defines"] == str(s) and not law.get("operators") and O.compatible(law.get("scope"), sa) \
                            and O.compatible(law.get("scope"), sb):
                        e = e.subs(s, self.sp_law(law)[1])
                        path.append(law["id"])
                        hit = True
                        break
            if not hit:
                break
        ea = e.subs({self.sym(k): v for k, v in ga.items()})
        eb = e.subs({self.sym(k): v for k, v in gb.items()})
        r = S_.simplify(ea / eb)
        if (r.free_symbols or sa != sb) and (sa or sb):  # fill from approved values, per side and scope
            fa, fb = {}, {}
            for m in sorted(str(x) for x in (ea.free_symbols | eb.free_symbols if sa != sb else r.free_symbols)):
                for side, sc, fill in (("a", sa, fa), ("b", sb, fb)):
                    vo = self._value_obj(m, sc)
                    if vo:
                        fill[self.sym(m)] = vo["si"]
                        path.append(vo["id"])
            r = S_.simplify(ea.subs(fa) / eb.subs(fb))
        if r.free_symbols:
            raise KCError(f"the ratio of {target} still depends on {', '.join(sorted(map(str, r.free_symbols)))}")
        return {"target": target, "ratio": float(r), "expression": f"{target} = {S_.sstr(e)}",
                "a": a, "b": b, "scope_a": sa, "scope_b": sb, "laws": path,
                "reading": f"{target}({a or sa}) / {target}({b or sb}) = {float(r):.4g}"}

    # ------------------------------------------------------------------ solve
    def solve(self, target: str, law_id: str | None = None) -> list[dict]:
        S = X.sp()
        target = target if target in self.reg.symbols else (self.reg.resolve(target) or target)
        out = []
        for law in self.laws:
            if law_id and law["id"] != law_id:
                continue
            lhs, rhs = self.sp_law(law)
            if self.sym(target) not in (lhs - rhs).free_symbols:
                continue
            try:
                sols = S.solve(S.Eq(lhs, rhs), self.sym(target))
            except NotImplementedError:
                sols = []
            for s in sols:
                out.append({"law": law["id"], "from": law["canonical"], "solution": f"{target} = {S.sstr(s)}"})
        return out

    # ------------------------------------------------------------------ composition, sensitivity, chain rule
    def compose(self, y: str, x: str, depth: int = 4):
        """Expression for y in which x appears explicitly, by substituting defining laws (depth-limited)."""
        S = X.sp()
        best = None
        frontier = [(self.sym(y), [])]
        for _ in range(depth + 1):
            nxt = []
            for e, path in frontier:
                if self.sym(x) in e.free_symbols:
                    if best is None or len(path) < len(best[1]):
                        best = (e, path)
                    continue
                for s in e.free_symbols:
                    # the least restricted law first: a scoped duplicate (observed: R = k1*lambda/NA scoped to
                    # "optical lithography") must not narrow conclusions the unscoped law supports
                    for law in sorted(self.laws, key=lambda l_: (len(l_.get("scope") or {}), l_["id"])):
                        if law["defines"] == str(s) and law["id"] not in path:
                            _, rhs = self.sp_law(law)
                            nxt.append((e.subs(s, rhs), path + [law["id"]]))
            if best:
                return best
            frontier = nxt[:200]
        return best if best else (None, [])

    def sensitivity(self, y: str, x: str) -> dict:
        S = X.sp()
        y = y if y in self.reg.symbols else (self.reg.resolve(y) or y)
        x = x if x in self.reg.symbols else (self.reg.resolve(x) or x)
        e, path = self.compose(y, x)
        if e is None:
            return {"y": y, "x": x, "sign": "none", "reason": f"no chain of approved laws connects {x} to {y}"}
        d = S.simplify(S.diff(e, self.sym(x)))
        sign = "+" if d.is_positive else "-" if d.is_negative else "0" if d.is_zero else "?"
        method = "symbolic"
        if sign == "?":
            sign, method = self.numeric_sign(d)
        el = S.simplify(d * self.sym(x) / e) if e != 0 else None
        out = {"y": y, "x": x, "expression": f"{y} = {S.sstr(e)}", "derivative": f"d{y}/d{x} = {S.sstr(d)}",
               "sign": sign, "sign_method": method, "laws": path}
        if el is not None and el.is_number:
            out["elasticity"] = float(el)
            out["reading"] = f"+1% {x} -> {float(el):+.3g}% {y} (locally)"
        elif el is not None:
            out["elasticity_expr"] = S.sstr(el)
        return out

    def ranges(self, name):
        sp_ = self.reg.symbols.get(name, {})
        rng = sp_.get("range") or self.reg.data["kinds"].get(sp_.get("kind"), {}).get("range")
        if rng:
            return float(rng[0]), float(rng[1])
        if self.reg.data["kinds"].get(sp_.get("kind"), {}).get("positive"):
            return None  # positive, unbounded: sampled log-uniformly
        return "any"

    def numeric_sign(self, d, n: int = 256):
        """Sign of an expression over the symbols' declared ranges by sampling (deterministic seed). Used only
        when the symbolic assumptions cannot decide; the method is reported as "sampled", never as a proof."""
        import random
        rnd = random.Random(7)
        syms = sorted(d.free_symbols, key=str)
        from sympy.core.function import AppliedUndef
        if any(self.ranges(str(s)) == "any" for s in syms) or d.atoms(AppliedUndef) or d.has(X._agg()):
            return "?", "undecided"
        f = X.sp().lambdify(syms, d, "math")
        signs = set()
        for _ in range(n):
            vals = []
            for s in syms:
                r = self.ranges(str(s))
                if r is None:
                    vals.append(10 ** rnd.uniform(-3, 3))
                else:
                    lo, hi = r
                    vals.append(lo + (hi - lo) * rnd.uniform(0.001, 0.999))
            try:
                v = f(*vals)
            except (ValueError, ZeroDivisionError, OverflowError):
                continue
            if isinstance(v, complex) or v != v:
                continue
            signs.add(1 if v > 0 else -1 if v < 0 else 0)
        if signs == {1}:
            return "+", "sampled over declared ranges"
        if signs == {-1}:
            return "-", "sampled over declared ranges"
        return "?", "undecided"

    def dataflow(self):
        """Edges input → defined symbol (laws), plus operator applications."""
        edges = {}
        for law in self.laws:
            for s in law["inputs"]:
                edges.setdefault(s, []).append((law["defines"], law["id"]))
        return edges

    def chain(self, y: str, x: str, max_paths: int = 6, max_len: int = 6) -> dict:
        """Chain rule from x to y along every dataflow path of approved laws (operators stay symbolic: dI/dm =
        Derivative(Image(m), m)). Inside one law, nested operators are differentiated by SymPy, so a law like
        F = sum((Resist(Image(m)) - T)^2) yields the whole chain at once. The total derivative is the sum over
        paths (multivariate chain rule)."""
        S = X.sp()
        y = y if y in self.reg.symbols else (self.reg.resolve(y) or y)
        x = x if x in self.reg.symbols else (self.reg.resolve(x) or x)
        edges = self.dataflow()
        paths = []

        def dfs(u, trail, laws):
            if len(paths) >= max_paths or len(trail) > max_len:
                return
            if u == y and laws:
                paths.append((list(trail), list(laws)))
                return
            for v, lid in edges.get(u, []):
                if v not in trail:
                    dfs(v, trail + [v], laws + [lid])
        dfs(x, [x], [])
        if not paths:
            return {"y": y, "x": x, "paths": [], "reason": f"no dataflow from {x} to {y} in approved laws"}
        out = []
        for trail, laws in sorted(paths, key=lambda p: -len(p[0])):
            factors = []
            for (u, v), lid in zip(zip(trail, trail[1:]), laws):
                law = self.objects[lid]
                _, rhs = self.sp_law(law)
                d = S.simplify(S.diff(rhs, self.sym(u)))
                factors.append({"factor": f"d{v}/d{u}", "value": S.sstr(d), "law": lid, "from": law["canonical"]})
            factors.reverse()
            out.append({"path": trail, "chain": f"d{y}/d{x} = " + " * ".join(f["factor"] for f in factors),
                        "factors": factors})
        best = out[0]
        return {"y": y, "x": x, "path": best["path"], "chain": best["chain"], "factors": best["factors"],
                "paths": out, "total": f"d{y}/d{x} = " + " + ".join(f"[{p['chain'].split(' = ', 1)[1]}]" for p in out)}

    # ------------------------------------------------------------------ effects computed from laws
    def law_effects(self, depth: int = 3) -> list[RU.Fact]:
        out, seen = [], set()
        quantities = {s for law in self.laws for s in [law["defines"]] + law["inputs"]}
        targets = {law["defines"] for law in self.laws if not law.get("operators")}
        for y in targets:
            for x in quantities - {y}:
                e, path = self.compose(y, x, depth)
                if e is None or any(self.objects[p].get("operators") for p in path):
                    continue
                d = X.sp().simplify(X.sp().diff(e, self.sym(x)))
                sg = "+" if d.is_positive else "-" if d.is_negative else self.numeric_sign(d)[0]
                if sg in ("+", "-"):
                    pred = "increases" if sg == "+" else "decreases"
                    if (pred, x, y) in seen:
                        continue
                    seen.add((pred, x, y))
                    scope = O.merge_scope(*[self.objects[p].get("scope") for p in path])
                    if scope is None:
                        continue
                    out.append(RU.Fact(pred, (x, y), True, scope, path,
                                       {"rule": "law-derivative", "laws": path,
                                        "derivative": f"d{y}/d{x} = {X.sp().sstr(d)}"}))
        return out

    def stated_facts(self) -> list[RU.Fact]:
        out = []
        for o in self.effects:
            out.append(RU.Fact(o["predicate"], o["args"], not o.get("negated"), o.get("scope"), [o["id"]], None))
        return out

    def consistency(self) -> dict:
        """Stated monotone effects against effects computed from laws.

        agree       same direction and sign
        contradict  same direction, opposite sign — the statement contradicts the mathematics
        reversed    cause and effect swapped (decreases(DOF, NA) where the laws make NA → DOF). An inverse of a
                    monotone function has the same sign, so a swapped statement with the same sign is consistent
                    as an inverse but names the wrong cause; with the opposite sign it is a contradiction."""
        computed = {(f.pred, f.args): f for f in self.law_effects()}
        flip = {"increases": "decreases", "decreases": "increases"}
        agree, contradict, reversed_ = [], [], []
        for f in self.stated_facts():
            if f.pred not in flip:
                continue
            pred = f.pred if f.truth else flip[f.pred]  # a denied increase is (at most) a non-increase: skip
            if not f.truth:
                continue
            same = computed.get((pred, f.args))
            opp = computed.get((flip[pred], f.args))
            rs = computed.get((pred, f.args[::-1]))
            ro = computed.get((flip[pred], f.args[::-1]))
            base = {"stated": f.support[0], "atom": f.id}
            if same and O.compatible(same.scope, f.scope):
                agree.append({**base, "computed_from": same.support})
            elif opp and O.compatible(opp.scope, f.scope):
                contradict.append({**base, "computed": opp.id, "computed_from": opp.support,
                                   "derivative": opp.proof.get("derivative")})
            elif ro and O.compatible(ro.scope, f.scope):
                contradict.append({**base, "computed": ro.id, "computed_from": ro.support, "reversed": True,
                                   "derivative": ro.proof.get("derivative"),
                                   "note": f"cause and effect swapped, and the sign is wrong: the laws give {ro.id}"})
            elif rs and O.compatible(rs.scope, f.scope):
                reversed_.append({**base, "computed": rs.id, "computed_from": rs.support,
                                  "derivative": rs.proof.get("derivative"),
                                  "note": f"consistent only as an inverse; the laws make {rs.args[0]} the cause: {rs.id}"})
        return {"agree": agree, "contradict": contradict, "reversed": reversed_}

    # ------------------------------------------------------------------ rules
    def rules(self) -> list[dict]:
        return RU.CORE_RULES + [{"name": o.get("name") or o["id"], "vars": o["vars"], "when": o["when"],
                                 "then": o["then"], "note": o.get("note", "")} for o in self.rule_objs]

    def factbase(self) -> RU.FactBase:
        fb = RU.FactBase(self.reg)
        for f in self.stated_facts() + self.law_effects():
            fb.add(f)
        for q, direction in self.reg.objectives.items():
            fb.add(RU.Fact("objective", (q, direction), True, {}, [], {"rule": "registry:objectives"}))
        fb.closure()
        return fb

    def reason(self) -> dict:
        fb = self.factbase()
        res = RU.run(fb, self.rules())
        res["tradeoffs"] = [d for d in res["derived"] if d["pred"] == "trade_off"]
        res["facts"] = len(fb.facts)
        return res

    def explain(self, fact_id: str, fb: RU.FactBase | None = None, depth: int = 6) -> dict:
        """The proof tree of a fact down to source objects (laws with their evidence, stated effects)."""
        fb = fb or self.factbase()
        if fb is not None and not any(f.id == fact_id for f in fb.facts):
            RU.run(fb, self.rules())
        idx = {f.id: f for f in fb.facts}

        def node(fid, d):
            f = idx.get(fid)
            if f is None:
                return {"id": fid, "missing": True}
            n = {"id": fid, "scope": f.scope, "support": f.support}
            if f.proof:
                n["by"] = f.proof.get("rule")
                if f.proof.get("derivative"):
                    n["derivative"] = f.proof["derivative"]
                if d > 0:
                    n["premises"] = [node(p, d - 1) for p in f.proof.get("premises", [])]
            return n
        return node(fact_id, depth)

    # ------------------------------------------------------------------ constraints
    def check(self, bindings: dict, scope: dict | None = None) -> list[dict]:
        given = self._inp(bindings)
        out = []
        for c in self.constraints:
            if not O.compatible(c.get("scope"), scope):
                continue
            tree = X.parse(c["canonical"])
            sym = c["symbol"]
            if c.get("form") == "condition":
                out.append(self._check_condition(c, tree, given, scope))
                continue
            f, _ = self.reg.unit(c.get("unit", ""))
            if sym not in given:
                try:
                    given_val = self._resolve(sym, given, scope or {}, 3, [], [], set())
                except Exception:  # noqa: BLE001
                    given_val = None
            else:
                given_val = given[sym]
            if given_val is None:
                out.append({"constraint": c["id"], "expr": c["canonical"], "unit": c.get("unit", ""), "status": "unknown",
                            "reason": f"no value for {sym}"})
                continue
            lhs_sym = tree[2][0] == "sym"
            num_node = tree[3] if lhs_sym else tree[2]
            limit = float(X.text(num_node)) * f
            a, b = (given_val, limit) if lhs_sym else (limit, given_val)
            ok = {"<=": a <= b, ">=": a >= b, "<": a < b, ">": a > b}[tree[1]]
            out.append({"constraint": c["id"], "expr": c["canonical"], "unit": c.get("unit", ""),
                        "status": "satisfied" if ok else "violated", "value": self._fmt(given_val, sym),
                        "evidence": [{k: e.get(k) for k in ("path", "lines", "quote")} for e in c.get("evidence", [])][:1]})
        return out

    def _check_condition(self, c, tree, given, scope):
        vals = {}
        for s in X.symbols(tree):
            v = given.get(s)
            if v is None:
                try:
                    v = self._resolve(s, given, scope or {}, 3, [], [], set())
                except Exception:  # noqa: BLE001
                    v = None
            if v is None:
                return {"constraint": c["id"], "expr": c["canonical"], "status": "unknown", "reason": f"no value for {s}"}
            vals[s] = v
        rel = X.to_sympy(tree, self.sym, self.fn).subs({self.sym(k): v for k, v in vals.items()})
        ok = bool(rel)
        return {"constraint": c["id"], "expr": c["canonical"], "status": "satisfied" if ok else "violated",
                "values": {k: self._fmt(v, k) for k, v in vals.items()}}

    def constraint_conflicts(self) -> list[dict]:
        """Pairs of constraints on the same symbol, in compatible scopes, with an empty feasible interval."""
        out = []
        bounds = []
        for c in self.constraints:
            if c.get("form") == "condition":
                continue
            tree = X.parse(c["canonical"])
            f, _ = self.reg.unit(c.get("unit", ""))
            lhs_sym = tree[2][0] == "sym"
            v = float(X.text(tree[3] if lhs_sym else tree[2])) * f
            op = tree[1] if lhs_sym else {"<=": ">=", ">=": "<=", "<": ">", ">": "<"}[tree[1]]
            bounds.append((c, op, v))
        for i, (c1, op1, v1) in enumerate(bounds):
            for c2, op2, v2 in bounds[i + 1:]:
                if c1["symbol"] != c2["symbol"] or not O.compatible(c1.get("scope"), c2.get("scope")):
                    continue
                lo = [(v, op) for v, op in ((v1, op1), (v2, op2)) if op in (">=", ">")]
                hi = [(v, op) for v, op in ((v1, op1), (v2, op2)) if op in ("<=", "<")]
                if lo and hi and (lo[0][0] > hi[0][0] or (lo[0][0] == hi[0][0] and "<" in hi[0][1] + lo[0][1].replace(">=", ""))):
                    out.append({"symbol": c1["symbol"], "constraints": [c1["id"], c2["id"]],
                                "exprs": [c1["canonical"] + " " + c1.get("unit", ""), c2["canonical"] + " " + c2.get("unit", "")]})
        return out

    def value_conflicts(self, tol: float = 0.01) -> list[dict]:
        """Two values of the same symbol in the same scope that differ by more than `tol` (relative)."""
        out = []
        for i, a in enumerate(self.values):
            for b in self.values[i + 1:]:
                if a["symbol"] == b["symbol"] and O.scope_key(a.get("scope")) == O.scope_key(b.get("scope")) \
                        and abs(a["si"] - b["si"]) > tol * max(abs(a["si"]), abs(b["si"]), 1e-300):
                    out.append({"symbol": a["symbol"], "objects": [a["id"], b["id"]], "scope": a.get("scope") or {},
                                "values": [f"{a['value']:g} {a.get('unit', '')}", f"{b['value']:g} {b.get('unit', '')}"]})
        return out

    # ------------------------------------------------------------------ overview
    def summary(self) -> dict:
        return {"laws": len(self.laws), "values": len(self.values), "effects": len(self.effects),
                "constraints": len(self.constraints), "rules": len(self.rule_objs) + len(RU.CORE_RULES),
                "symbols": len(self.reg.symbols), "registry": self.reg.fingerprint()}


__all__ = ["Engine", "KCError"]
