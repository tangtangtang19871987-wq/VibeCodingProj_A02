"""Dimension (type) inference: give symbols of unknown dimension the dimension the knowledge implies.

A symbol whose kind has no dimension ("generic", "cost") switches dimensional analysis off wherever it occurs.
Observed with an induced pack: the resolution limit R was "generic", so the cost function
C = sum(w * EPE^2) + R — where R is a regularisation term — passed, the two meanings of R were silently merged,
and the engine chained the Rayleigh law into the cost function (spurious trade-offs "NA trades cost against DOF").

Inference works like unit inference in a type checker, from what the objects say:

  law      X = rhs           X has the dimension of rhs, when every symbol in rhs has a known dimension
  value    X = 13.5 nm       X has the dimension of the unit
  bound    X >= 40 nm        idem

Each symbol gets the dimension its evidence agrees on (votes; disagreement is reported, not resolved). The
symbol's kind becomes an existing kind with that dimension (preferring the most common one), or a new kind
`dim_<dimension>`. Applying the inference and re-validating every object then exposes conflations
automatically: an object that passed only because a dimension was unknown now fails with a precise message.
Iterates to a fixpoint (a newly typed symbol can type the next one).
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from ..store import KB, atomic_write
from . import expr as X
from . import objects as O
from .registry import Registry

PREFERRED = {"L": "length", "T": "time", "1": "ratio", "E·L^-2": "dose", "I": "intensity", "L^2": "area",
             "T^-1": "frequency"}


def _unknown(reg: Registry, s: str) -> bool:
    try:
        return reg.dim_of(s).any
    except X.ExprError:
        return False


def infer(reg: Registry, objects: list[dict], max_rounds: int = 4) -> dict:
    """{symbol: {"dim": str, "votes": {...}, "from": [...]}} for symbols of unknown dimension, plus conflicts."""
    assigned: dict[str, X.Dim] = {}
    conflicts: dict[str, dict] = {}
    from_: dict[str, list] = defaultdict(list)

    def dim_of(s):
        if s in assigned:
            return assigned[s]
        return reg.dim_of(s)

    for _ in range(max_rounds):
        votes: dict[str, Counter] = defaultdict(Counter)  # weighted: a law's right side is strong evidence,
        # a dimensionless unit ("x", "%", none) is weak — it is often a ratio or an omitted unit (observed:
        # "R = 0.4 x" was "0.4 times lambda/NA", not a resolution)
        for o in objects:
            try:
                if o["kind"] == "law":
                    t = X.parse(o["canonical"])
                    lhs = t[2][1]
                    if lhs in reg.symbols and _unknown(reg, lhs) and lhs not in assigned:
                        notes: list = []
                        d = X.dimension(t[3], dim_of, reg.op_sig, notes)
                        if not d.any and not notes:
                            votes[lhs][str(d)] += 2
                            from_[lhs].append(o["id"])
                elif o["kind"] in ("value", "constraint") and o.get("symbol") in reg.symbols and o.get("unit") is not None:
                    s = o["symbol"]
                    if _unknown(reg, s) and s not in assigned and (o["kind"] == "value" or o.get("form") == "bound"):
                        _, ud = reg.unit(o.get("unit") or "")
                        votes[s][str(ud)] += 0.5 if ud.dimensionless else 1
                        from_[s].append(o["id"])
            except (X.ExprError, KeyError):
                continue
        new = 0
        for s, c in votes.items():
            (d, n), *rest = c.most_common()
            if rest and rest[0][1] == n:
                conflicts[s] = dict(c)
                continue
            if rest:
                conflicts[s] = dict(c)
            assigned[s] = X.Dim.parse(d.replace("·", "*").replace("^-1", "^-1")) if d != "1" else X.Dim()
            new += 1
        if not new:
            break
    return {"assigned": {s: {"dim": str(d), "from": from_[s][:5]} for s, d in assigned.items()}, "conflicts": conflicts}


def kind_for(reg: Registry, dim: str) -> str:
    want = X.Dim() if dim == "1" else X.Dim.parse(dim.replace("·", "*"))
    if dim in PREFERRED and PREFERRED[dim] in reg.data["kinds"]:
        return PREFERRED[dim]
    for k, v in reg.data["kinds"].items():
        try:
            if X.Dim.parse(v.get("dim", "*")) == want:
                return k
        except Exception:  # noqa: BLE001
            continue
    return "dim_" + re.sub(r"[^A-Za-z0-9]+", "_", dim).strip("_")


def apply(kb: KB, include_proposed: bool = True) -> dict:
    """Infer, write the kinds into the active pack (or the KB registry), re-validate every object.
    Returns the inference and the objects that now fail (with their errors): the exposed conflations."""
    reg = Registry.load(kb)
    objs = O.load_all(kb, ("approved", "proposed") if include_proposed else "approved")
    res = infer(reg, objs)
    if not res["assigned"]:
        return {**res, "now_invalid": []}
    pack = reg.data.get("pack")
    path = (kb.root / "compute" / "packs" / f"{pack}.json") if pack else None
    if path is None or not path.exists():
        path = kb.root / "compute" / "registry.json"
    data = json.loads(path.read_text("utf-8")) if path.exists() else {}
    data.setdefault("symbols", {})
    data.setdefault("kinds", {})
    for s, a in res["assigned"].items():
        k = kind_for(reg, a["dim"])
        if k not in reg.data["kinds"] and k not in data["kinds"]:
            data["kinds"][k] = {"dim": a["dim"].replace("·", "*"), "label": f"inferred dimension {a['dim']}"}
        spec = dict(data["symbols"].get(s) or reg.symbols[s])
        spec["kind"] = k
        spec["kind_inferred_from"] = a["from"]
        data["symbols"][s] = spec
        a["kind"] = k
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=1))
    reg2 = Registry.load(kb)
    invalid = []
    for o in objs:
        v = O.validate(o, reg2, None, require_evidence=False)
        if not v["ok"]:
            invalid.append({"id": o["id"], "object": o.get("canonical") or o.get("symbol"), "errors": v["errors"][:2]})
    return {**res, "written_to": path.name, "now_invalid": invalid}


__all__ = ["infer", "apply", "kind_for"]
