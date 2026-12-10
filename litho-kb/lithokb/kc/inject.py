"""Error-injection benchmark: how many errors of each known kind do the checkers catch, at what false-alarm rate?

Starting from a set of approved objects (assumed clean), each injection mutates one object or adds one, then
every checker runs on the result:

  gate          objects.validate: grammar, vocabulary, dimensions, units, ranges, types, verbatim evidence
  consistency   stated effects vs effects computed from laws (contradict / reversed)
  constraints   conflicting constraints (empty feasible interval)
  values        two values of one symbol in one scope
  bridges       a symbol bridging unrelated law groups (possible conflation)

An injection counts as detected by a checker when that checker flags the injected object (or, for a bridge, its
symbol). The same checkers on the clean set give the false alarms. Error kinds that no checker is designed for
are included on purpose (a wrong numeric coefficient in a law, a flipped effect no formula covers): the benchmark
should show where the system is blind, not only where it sees.
"""
from __future__ import annotations

import copy
from collections import defaultdict

from ..store import KB
from . import ir
from . import objects as O
from .engine import Engine
from .registry import Registry


def _flags(kb: KB, objs: list[dict], reg: Registry, tc: dict) -> dict:
    """Checker → set of flagged object ids (bridges: flagged symbols)."""
    flags = defaultdict(set)
    valid = []
    for o in objs:
        v = O.validate(o, reg, kb, text_cache=tc)
        if not v["ok"]:
            flags["gate"].add(o["id"])
        else:
            if any(n.startswith("evidence not found") for n in v["notes"]):
                flags["evidence"].add(o["id"])
            no = {**v["object"], "id": o["id"], "status": "approved"}
            valid.append(no)
            if any(e.get("check") == "moved" for e in no.get("evidence", [])):
                flags["citation"].add(o["id"])
    e = Engine(kb, objects=valid, reg=reg)
    c = e.consistency()
    for x in c["contradict"]:
        flags["consistency"].add(x["stated"])
    for x in c["reversed"]:
        flags["consistency"].add(x["stated"])
    for x in e.constraint_conflicts():
        flags["constraints"].update(x["constraints"])
    for x in e.value_conflicts():
        flags["values"].update(x["objects"])
    for b in ir.bridges(valid):
        flags["bridges"].add(b["symbol"])
    return flags


def injections(base: list[dict], reg: Registry, kb: KB) -> list[dict]:
    """(kind, description, mutated object list, target id or symbol) for every applicable injection."""
    out = []
    law_pairs = set()
    eng = Engine(kb, objects=[{**o, "status": "approved"} for o in base], reg=reg)
    for f in eng.law_effects():
        law_pairs.add(f.args)
    flip = {"increases": "decreases", "decreases": "increases"}

    def mutated(o, **changes):
        n = copy.deepcopy(o)
        n.update(changes)
        n["id"] = O.make_id({**n, "canonical": n.get("canonical") if "expr" not in changes else None})
        return n

    def replace(o, n):
        return [n if x["id"] == o["id"] else x for x in base]

    for o in base:
        k = o["kind"]
        if k == "effect" and o["predicate"] in flip and not o.get("negated"):
            covered = tuple(o["args"]) in law_pairs or tuple(o["args"][::-1]) in law_pairs
            n = mutated(o, predicate=flip[o["predicate"]])
            out.append({"kind": "effect sign flipped" + ("" if covered else " (no formula covers it)"),
                        "objs": replace(o, n), "target": n["id"], "desc": f"{o['predicate']}{tuple(o['args'])} -> {n['predicate']}"})
            if covered:
                n2 = mutated(o, args=list(o["args"][::-1]), predicate=flip[o["predicate"]])
                out.append({"kind": "effect cause/effect swapped, sign wrong", "objs": replace(o, n2), "target": n2["id"],
                            "desc": f"{o['predicate']}{tuple(o['args'])} -> {n2['predicate']}{tuple(n2['args'])}"})
        if k == "law":
            t = o["canonical"]
            if "^2" in t:
                out.append({"kind": "law: wrong exponent (dimension)", "objs": replace(o, mutated(o, expr=t.replace("^2", "", 1), canonical=None)),
                            "target": None, "desc": t + " -> " + t.replace("^2", "", 1)})
            if "lambda" in t:
                bad = t.replace("lambda", "lambda^2", 1)
                out.append({"kind": "law: wrong exponent (dimension)", "objs": replace(o, mutated(o, expr=bad, canonical=None)),
                            "target": None, "desc": t + " -> " + bad})
                typo = t.replace("lambda", "lamda", 1)
                out.append({"kind": "law: misspelled symbol", "objs": replace(o, mutated(o, expr=typo, canonical=None)),
                            "target": None, "desc": t + " -> " + typo})
            if " / " in t and "^" not in t.split(" / ")[-1]:
                lhs, rhs = t.split(" = ", 1)
                bad = f"{lhs} = 2 * {rhs}"
                out.append({"kind": "law: wrong numeric coefficient (no checker designed for it)",
                            "objs": replace(o, mutated(o, expr=bad, canonical=None)), "target": None, "desc": t + " -> " + bad})
        if k == "value":
            u = o.get("unit", "")
            if u not in ("", "1", "x", "%"):
                out.append({"kind": "value: wrong unit (dimension)", "objs": replace(o, mutated(o, unit="s")), "target": None,
                            "desc": f"{o['symbol']} = {o['value']:g} {u} -> s"})
            if (reg.data["kinds"].get(reg.symbols.get(o["symbol"], {}).get("kind"), {}) or {}).get("range"):
                hi = float(reg.data["kinds"][reg.symbols[o["symbol"]]["kind"]]["range"][1])
                out.append({"kind": "value: out of physical range", "objs": replace(o, mutated(o, value=hi * 2)), "target": None,
                            "desc": f"{o['symbol']} = {o['value']:g} -> {hi * 2:g}"})
            dup = mutated(o, value=o["value"] * 1.5)
            dup["evidence"] = o.get("evidence")
            out.append({"kind": "value: conflicting duplicate in the same scope", "objs": base + [dup], "target": dup["id"],
                        "desc": f"{o['symbol']} = {o['value']:g} and {dup['value']:g} {u} in {o.get('scope') or {}}"})
        if k in ("law", "value", "effect", "constraint") and o.get("evidence"):
            ev = copy.deepcopy(o["evidence"])
            ev[0]["quote"] = "This sentence was never written in the source document at all."
            ev[0].pop("check", None)
            out.append({"kind": "fabricated quote", "objs": replace(o, mutated(o, evidence=ev)), "target": None,
                        "desc": f"{o['id']} quote replaced"})
        if k == "constraint" and o.get("form") == "bound":
            t = o["canonical"]
            lhs, op, num = t.split(" ", 2)
            v = float(num)
            opp = {">=": "<=", ">": "<", "<=": ">=", "<": ">"}[op]
            n = mutated(o, expr=f"{lhs} {opp} {v * (0.5 if op in ('>=', '>') else 2):g}", canonical=None)
            out.append({"kind": "constraint: contradicting constraint added", "objs": base + [n], "target": "constraint-pair",
                        "desc": f"{t} and {n['expr']}"})
    # a same-dimension conflation: theta re-used for a diffraction angle in another document
    syms = reg.symbols
    if "theta" in syms and "lambda" in syms:
        conf = {"kind": "law", "expr": "theta = asin(lambda / gap)", "source": "extracted",
                "new_symbols": {"gap": {"kind": "length", "label": "slit width"}},
                "evidence": [{"path": "asml/03.md", "lines": "37", "quote": "sin"}]}
        conf["id"] = "law-conflation0"
        out.append({"kind": "same-dimension symbol conflation", "objs": base + [conf], "target": "theta",
                    "desc": "theta = asin(lambda / gap) added (diffraction angle bound to the lens angle)"})
    return out


def run(kb: KB, base: list[dict] | None = None) -> dict:
    reg = Registry.load(kb)
    base = base or [o for o in O.load_all(kb, "approved")]
    tc: dict = {}
    clean = _flags(kb, base, reg, tc)
    alarms = {k: sorted(v) for k, v in clean.items()}
    per_kind = defaultdict(lambda: {"n": 0, "detected": 0, "by": defaultdict(int), "missed": []})
    for inj in injections(base, reg, kb):
        f = _flags(kb, inj["objs"], reg, tc)
        new = {k: v - clean.get(k, set()) for k, v in f.items()}
        tgt = inj["target"]
        hit = set()
        for k, v in new.items():
            if tgt is None and v:              # a mutation flagged by any checker: the mutated object is the only change
                hit.add(k)
            elif tgt == "constraint-pair" and k == "constraints" and v:
                hit.add(k)
            elif tgt in v:
                hit.add(k)
        row = per_kind[inj["kind"]]
        row["n"] += 1
        if hit:
            row["detected"] += 1
            for k in hit:
                row["by"][k] += 1
        else:
            row["missed"].append(inj["desc"])
    rows = {k: {"n": v["n"], "detected": v["detected"], "rate": round(v["detected"] / v["n"], 3),
                "by": dict(v["by"]), "missed": v["missed"][:5]} for k, v in sorted(per_kind.items())}
    tot = sum(v["n"] for v in rows.values())
    det = sum(v["detected"] for v in rows.values())
    return {"base_objects": len(base), "injections": tot, "detected": det, "rate": round(det / tot, 3) if tot else None,
            "by_kind": rows, "false_alarms_on_clean_set": alarms}


__all__ = ["run", "injections"]


