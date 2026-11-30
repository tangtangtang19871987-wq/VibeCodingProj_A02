"""Rules over typed facts: three-valued forward chaining with scopes, rebuttals and proofs.

A fact is an atom  predicate(arg, …)  with a truth value and a scope:

  true      an approved effect object (or a fact derived by a rule / computed from a law)
  false     an approved *negated* object: a source explicitly denies the relation
  unknown   nothing is known — the default. Unknown is never treated as false (no closed-world assumption).

  contested the same atom is asserted true and false in compatible scopes. A contested atom is neither true nor
            false for inference: every rule that needs it is blocked, and the conflict is reported.

A rule  when: [atoms] → then: atom  fires only when every condition is TRUE in one combined scope. A negated
condition ["not", p, …] needs an explicit FALSE fact (strong negation). For every rule instance the engine
reports what happened:

  derived   all conditions true → new fact, with a proof (rule + premise facts) and the merged scope
  pending   no condition false, but some unknown → "would follow if …" (a question worth asking or probing)
  blocked   a condition is false or contested → nothing is derived, the reason is recorded

Facts from different scopes (DUV vs EUV) are never combined: scopes must agree on every key they share.
Transitive, symmetric and inverse predicate properties (registry) are applied before the rules, with proofs too.
"""
from __future__ import annotations

from .objects import compatible, merge_scope

CORE_RULES = [
    {"name": "improves-when-lowered", "vars": {"P": "quantity", "X": "quantity"},
     "when": [["decreases", "P", "X"], ["objective", "X", "minimize"]], "then": ["improves", "P", "X"],
     "note": "lowering X is better, and raising P lowers X"},
    {"name": "improves-when-raised", "vars": {"P": "quantity", "X": "quantity"},
     "when": [["increases", "P", "X"], ["objective", "X", "maximize"]], "then": ["improves", "P", "X"]},
    {"name": "worsens-when-raised", "vars": {"P": "quantity", "X": "quantity"},
     "when": [["increases", "P", "X"], ["objective", "X", "minimize"]], "then": ["worsens", "P", "X"]},
    {"name": "worsens-when-lowered", "vars": {"P": "quantity", "X": "quantity"},
     "when": [["decreases", "P", "X"], ["objective", "X", "maximize"]], "then": ["worsens", "P", "X"]},
    {"name": "trade-off", "vars": {"P": "quantity", "X": "quantity", "Y": "quantity"},
     "when": [["improves", "P", "X"], ["worsens", "P", "Y"]], "then": ["trade_off", "X", "Y", "P"],
     "note": "raising P improves X but worsens Y"},
]
OPPOSITE = {"increases": "decreases", "decreases": "increases"}
# predicates only the engine produces (they may appear in rule heads, never in asserted objects)
DERIVED_PREDICATES = {"improves": 2, "worsens": 2, "trade_off": 3, "objective": 2}


class Fact:
    __slots__ = ("pred", "args", "truth", "scope", "support", "proof", "id")

    def __init__(self, pred, args, truth, scope=None, support=None, proof=None):
        self.pred, self.args, self.truth = pred, tuple(args), truth
        self.scope = dict(scope or {})
        self.support = list(support or [])  # object ids
        self.proof = proof  # {"rule": name, "premises": [fact ids]} for derived facts
        self.id = f"{pred}({', '.join(self.args)})" + ("" if truth else " = false")

    def as_dict(self):
        return {"id": self.id, "pred": self.pred, "args": list(self.args), "truth": self.truth,
                "scope": self.scope, "support": self.support, "proof": self.proof}


def check_rule(o: dict, reg) -> list[str]:
    """Static checks for a rule object: known predicates, arities, declared variable types, safety (every
    variable of the head and of a negated condition is bound by a positive condition)."""
    errs = []
    vars_ = o.get("vars") or {}
    if not isinstance(vars_, dict) or not vars_:
        return ["a rule declares its variables: vars {name: quantity|any}"]
    for v, t in vars_.items():
        if t not in ("quantity", "any"):
            errs.append(f"variable {v}: type must be quantity or any, got {t!r}")
    when, then = o.get("when") or [], o.get("then")
    if not when or not isinstance(then, list):
        return errs + ["a rule needs when: [atoms] and then: atom"]
    bound = set()

    def arity(p):
        if p in reg.predicates:
            return len(reg.predicates[p]["args"]), reg.predicates[p]["args"]
        if p in DERIVED_PREDICATES:
            return DERIVED_PREDICATES[p], ["any"] * DERIVED_PREDICATES[p]
        return None, None

    for atom in when:
        neg = atom[:1] == ["not"]
        p, args = (atom[1], atom[2:]) if neg else (atom[0], atom[1:])
        n, types = arity(p)
        if n is None:
            errs.append(f"unknown predicate {p!r} in a condition")
            continue
        if len(args) != n:
            errs.append(f"{p} takes {n} arguments, got {len(args)}")
            continue
        for want, a in zip(types, args):
            if a in vars_ and want == "quantity" and vars_[a] != "quantity":
                errs.append(f"variable {a} is used as a quantity in {p} but declared {vars_[a]}")
        if not neg:
            bound |= {a for a in args if a in vars_}
    for atom in when:
        if atom[:1] == ["not"]:
            free = [a for a in atom[2:] if a in vars_ and a not in bound]
            if free:
                errs.append(f"unsafe rule: {free} appear only in a negated condition")
    p, args = then[0], then[1:]
    n, _ = arity(p)
    if n is None:
        errs.append(f"unknown predicate {p!r} in the conclusion")
    elif len(args) != n:
        errs.append(f"{p} takes {n} arguments, got {len(args)}")
    free = [a for a in args if a in vars_ and a not in bound]
    if free:
        errs.append(f"unsafe rule: conclusion variables {free} are not bound by a condition")
    return errs


class FactBase:
    def __init__(self, reg):
        self.reg = reg
        self.facts: list[Fact] = []
        self.by_pred: dict[str, list[Fact]] = {}
        self.conflicts: list[dict] = []

    def add(self, f: Fact) -> bool:
        for g in self.by_pred.get(f.pred, []):
            if g.args == f.args and g.truth == f.truth and g.scope == f.scope:
                g.support = list(dict.fromkeys(g.support + f.support))
                return False
        self.facts.append(f)
        self.by_pred.setdefault(f.pred, []).append(f)
        return True

    def truth(self, pred, args, scope) -> tuple[str, list[Fact]]:
        """'true' / 'false' / 'contested' / 'unknown' for an atom within a scope, with the facts used."""
        hits = [f for f in self.by_pred.get(pred, []) if f.args == tuple(args) and compatible(f.scope, scope)]
        t = [f for f in hits if f.truth]
        fl = [f for f in hits if not f.truth]
        opp = OPPOSITE.get(pred)
        if opp and t:  # increases(x, y) and decreases(x, y) both asserted: the effect is contested
            fl += [f for f in self.by_pred.get(opp, []) if f.args == tuple(args) and f.truth and compatible(f.scope, scope)]
        if t and fl:
            return "contested", t + fl
        if t:
            return "true", t
        if fl:
            return "false", fl
        return "unknown", []

    def closure(self):
        """Apply symmetric / inverse / transitive properties (bounded), with proofs."""
        for _ in range(4):
            new = []
            for f in list(self.facts):
                if not f.truth or len(f.args) != 2:
                    continue
                spec = self.reg.predicates.get(f.pred, {})
                if spec.get("symmetric"):
                    new.append(Fact(f.pred, f.args[::-1], True, f.scope, f.support,
                                    {"rule": f"symmetric:{f.pred}", "premises": [f.id]}))
                if spec.get("inverse"):
                    new.append(Fact(spec["inverse"], f.args[::-1], True, f.scope, f.support,
                                    {"rule": f"inverse:{f.pred}", "premises": [f.id]}))
                if spec.get("transitive"):
                    for g in self.by_pred.get(f.pred, []):
                        if g.truth and g.args[0] == f.args[1] and g.args[1] != f.args[0] and compatible(f.scope, g.scope):
                            new.append(Fact(f.pred, (f.args[0], g.args[1]), True, merge_scope(f.scope, g.scope),
                                            f.support + g.support,
                                            {"rule": f"transitive:{f.pred}", "premises": [f.id, g.id]}))
            if not any([self.add(x) for x in new]):
                break

    def find_conflicts(self):
        seen = set()
        for f in self.facts:
            if not f.truth:
                for g in self.by_pred.get(f.pred, []):
                    if g.truth and g.args == f.args and compatible(f.scope, g.scope) and (f.id, g.id) not in seen:
                        seen.add((f.id, g.id))
                        self.conflicts.append({"atom": g.id, "asserted": g.support, "denied": f.support,
                                               "scope": merge_scope(f.scope, g.scope)})
        # opposite monotone effects in compatible scopes are contradictory claims as well
        for f in self.by_pred.get("increases", []):
            for g in self.by_pred.get("decreases", []):
                if f.truth and g.truth and f.args == g.args and compatible(f.scope, g.scope):
                    self.conflicts.append({"atom": f"increases/decreases({', '.join(f.args)})",
                                           "asserted": f.support, "denied": g.support,
                                           "scope": merge_scope(f.scope, g.scope)})
        return self.conflicts


def run(fb: FactBase, rules: list[dict], max_rounds: int = 6) -> dict:
    """Forward chaining to a fixpoint. Returns {derived, pending, blocked} (lists of dicts)."""
    derived, pending, blocked = [], {}, {}
    contested_atoms = set()
    for c in fb.find_conflicts():
        contested_atoms.add(c["atom"])
    for _ in range(max_rounds):
        added = 0
        for rule in rules:
            for res in _instances(fb, rule):
                key = (rule["name"], res["head"])
                if res["status"] == "derived":
                    p, args = res["head_atom"][0], res["head_atom"][1:]
                    f = Fact(p, args, True, res["scope"], res["support"],
                             {"rule": rule["name"], "premises": res["premises"], "note": rule.get("note", "")})
                    if fb.add(f):
                        added += 1
                        derived.append(f.as_dict())
                    pending.pop(key, None)
                elif res["status"] == "pending":
                    pending.setdefault(key, {"rule": rule["name"], "would_derive": res["head"], "missing": res["missing"],
                                             "have": res["premises"], "scope": res["scope"]})
                else:
                    blocked.setdefault(key, {"rule": rule["name"], "conclusion": res["head"], "reason": res["reason"],
                                             "have": res["premises"], "scope": res["scope"]})
        if not added:
            break
    done = {(d["proof"]["rule"], d["id"]) for d in derived}
    return {"derived": derived,
            "pending": [v for k, v in pending.items() if k not in done],
            "blocked": [v for k, v in blocked.items() if k not in done],
            "conflicts": fb.conflicts}


def _instances(fb: FactBase, rule: dict):
    vars_ = rule["vars"]
    when = rule["when"]
    positives = [a for a in when if a[:1] != ["not"]]
    order = sorted(positives, key=lambda a: -sum(x not in vars_ for x in a[1:])) + [a for a in when if a[:1] == ["not"]]

    def atom_of(a, b):
        neg = a[:1] == ["not"]
        p, args = (a[1], a[2:]) if neg else (a[0], a[1:])
        return neg, p, [b.get(x, x) if x in vars_ else x for x in args]

    def typed_ok(b):
        return all(vars_.get(v) != "quantity" or fb.reg.is_quantity(val) for v, val in b.items())

    def walk(i, b, scope, prem, support, missing):
        if i == len(order):
            if typed_ok(b):
                yield b, scope, prem, support, missing, None
            return
        neg, p, args = atom_of(order[i], b)
        free = [j for j, (orig, val) in enumerate(zip(order[i][2 if neg else 1:], args)) if orig in vars_ and orig not in b]
        if free and not neg:
            for f in fb.by_pred.get(p, []):
                if not f.truth or len(f.args) != len(args):
                    continue
                nb = dict(b)
                ok = True
                for orig, val, fa in zip(order[i][1:], args, f.args):
                    if orig in vars_:
                        if orig in nb and nb[orig] != fa:
                            ok = False
                            break
                        nb[orig] = fa
                    elif val != fa:
                        ok = False
                        break
                if not ok or not compatible(scope, f.scope):
                    continue
                t, used = fb.truth(p, f.args, merge_scope(scope, f.scope))
                if t == "contested":
                    yield nb, scope, prem + [x.id for x in used], support, missing, f"{f.id} is contested (asserted and denied)"
                    continue
                yield from walk(i + 1, nb, merge_scope(scope, f.scope), prem + [f.id], support + f.support, missing)
            return
        if free:  # unsafe negation (rejected by check_rule) — skip
            return
        t, used = fb.truth(p, args, scope)
        want = "false" if neg else "true"
        atom_txt = ("not " if neg else "") + f"{p}({', '.join(args)})"
        if t == want:
            sc = scope
            for f in used:
                sc = merge_scope(sc, f.scope)
            yield from walk(i + 1, b, sc, prem + [f.id for f in used], support + [s for f in used for s in f.support], missing)
        elif t == "unknown":
            yield from walk(i + 1, b, scope, prem, support, missing + [atom_txt])
        elif t == "contested":
            yield b, scope, prem + [f.id for f in used], support, missing, f"{atom_txt}: contested (asserted and denied)"
        else:
            yield b, scope, prem + [f.id for f in used], support, missing, f"{atom_txt} is false"

    for b, scope, prem, support, missing, reason in walk(0, {}, {}, [], [], []):
        head_atom = [rule["then"][0]] + [b.get(x, x) for x in rule["then"][1:]]
        head = f"{head_atom[0]}({', '.join(head_atom[1:])})"
        if reason:
            yield {"status": "blocked", "head": head, "head_atom": head_atom, "reason": reason, "premises": prem,
                   "scope": scope, "support": support}
        elif missing:
            yield {"status": "pending", "head": head, "head_atom": head_atom, "missing": missing, "premises": prem,
                   "scope": scope, "support": support}
        else:
            yield {"status": "derived", "head": head, "head_atom": head_atom, "premises": list(dict.fromkeys(prem)),
                   "scope": scope or {}, "support": list(dict.fromkeys(support))}


__all__ = ["Fact", "FactBase", "run", "check_rule", "CORE_RULES", "DERIVED_PREDICATES"]
