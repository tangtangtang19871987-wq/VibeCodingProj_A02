"""Computable knowledge objects: strict schema, deterministic validation, file-native store with review status.

Five kinds, each a typed record (never free text):

  law         {"expr": "R = k1 * lambda / NA"}                     an equation; its left side is the symbol it defines
  value       {"symbol": "lambda", "value": 13.5, "unit": "nm"}     a quantity's value in a scope
  effect      {"predicate": "decreases", "args": ["NA", "DOF"]}    a typed relation (qualitative, monotone)
              "negated": true records a source that *denies* the relation (a rebuttal)
  constraint  {"expr": "spacing >= 40", "unit": "nm"}              an inequality on a symbol, in a scope
  rule        {"vars": {...}, "when": [atoms], "then": atom}       a Horn rule over predicates (see rules.py)

Common fields: id, scope ({"technology": "EUV"} — knowledge from different scopes is never combined), evidence
([{path, lines, quote}] — verified against the source text), status (proposed → approved / rejected, by a human),
source (extracted / human / derived), new_symbols / new_operators (vocabulary the object needs; validated by the
registry's growth rules).

`validate()` is the gate between language-model semantics and computable knowledge. An object is rejected when
its expression is outside the grammar, names an unknown symbol / operator / predicate / unit, mixes dimensions,
has arguments of the wrong type, cites no evidence, or cites a quote that is not in the source. Notes record what
could only be checked partially (a symbol of unknown dimension).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from ..store import KB, atomic_write
from . import expr as X
from .registry import Registry

KINDS = ("law", "value", "effect", "constraint", "rule")
STATUSES = ("proposed", "approved", "rejected")
GOOD_EVIDENCE = ("exact", "elided", "moved", "measured")


def _measured_ok(e: dict) -> bool:
    """A simulation probe record: what was varied, on which layouts, with which simulator, and the result."""
    p = e.get("probe") or {}
    return bool(p.get("simulator")) and bool(p.get("layouts")) and isinstance(p.get("grad"), (int, float)) \
        and isinstance(p.get("agree"), (int, float))


def _dir(kb: KB) -> Path:
    return kb.root / "compute" / "objects"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def scope_key(scope: dict | None) -> str:
    return json.dumps(sorted((str(k), str(v)) for k, v in (scope or {}).items()), ensure_ascii=False)


def compatible(a: dict | None, b: dict | None) -> bool:
    """Two scopes can be combined when they agree on every key both define."""
    a, b = a or {}, b or {}
    return all(str(a[k]).lower() == str(b[k]).lower() for k in a.keys() & b.keys())


def merge_scope(*scopes) -> dict | None:
    out: dict = {}
    for s in scopes:
        for k, v in (s or {}).items():
            if k in out and str(out[k]).lower() != str(v).lower():
                return None
            out[k] = v
    return out


def content_key(o: dict) -> str:
    """Identity of an object's *content* (independent of evidence and status): same content = same object."""
    k = o.get("kind")
    if k in ("law", "constraint"):
        core = [k, o.get("canonical") or o.get("expr"), o.get("unit", "")]
    elif k == "value":
        core = [k, o.get("symbol"), float(o.get("value", 0)), o.get("unit", "")]
    elif k == "effect":
        core = [k, o.get("predicate"), list(o.get("args", [])), bool(o.get("negated"))]
    else:
        core = [k, o.get("name") or json.dumps([o.get("when"), o.get("then")], ensure_ascii=False)]
    return json.dumps(core + [scope_key(o.get("scope"))], ensure_ascii=False)


def make_id(o: dict) -> str:
    return f"{o['kind'][:3]}-" + hashlib.sha256(content_key(o).encode()).hexdigest()[:10]


# ------------------------------------------------------------------------------------------ validation

def validate(o: dict, reg: Registry, kb: KB | None = None, require_evidence: bool = True,
             text_cache: dict | None = None) -> dict:
    """{ok, errors, notes, object} — `object` is the normalised record (canonical expression, verified evidence)."""
    errs, notes = [], []
    o = json.loads(json.dumps(o or {}, ensure_ascii=False))
    k = o.get("kind")
    if k not in KINDS:
        return {"ok": False, "errors": [f"kind must be one of {KINDS}, got {k!r}"], "notes": [], "object": o}
    # vocabulary the object brings with it — checked first, then used for the rest of the validation
    new_syms = o.get("new_symbols") or {}
    new_ops = o.get("new_operators") or {}
    for name, spec in new_syms.items():
        if name in reg.symbols:
            # observed: "theta" declared as a diffraction angle while the registry's theta is the lens acceptance
            # angle — one name, two quantities, and the engine then chains laws that have nothing to do with each
            # other. Re-declaring an existing name with another meaning is rejected: pick a new name.
            cur = reg.symbols[name]
            spec = spec if isinstance(spec, dict) else {}
            same_kind = spec.get("kind", cur["kind"]) == cur["kind"]
            same_label = not spec.get("label") or _same_meaning(spec.get("label", ""), cur.get("label", ""))
            if not (same_kind and same_label):
                errs.append(f"{name!r} already means {cur.get('label') or cur['kind']!r}; this object declares "
                            f"{spec.get('label') or spec.get('kind')!r}. If it is the same quantity, do not declare "
                            f"it; otherwise use a new name (e.g. {name}_{(spec.get('label') or 'x').split()[0].lower()[:6]})")
            continue
        errs += reg.check_new_symbol(name, spec if isinstance(spec, dict) else {})
    for name, spec in new_ops.items():
        if name in reg.operators:
            continue
        errs += reg.check_new_operator(name, spec if isinstance(spec, dict) else {})
    if errs:
        return {"ok": False, "errors": errs, "notes": notes, "object": o}
    r = reg.with_additions({n: s for n, s in new_syms.items() if n not in reg.symbols},
                           {n: s for n, s in new_ops.items() if n not in reg.operators})
    if not isinstance(o.get("scope", {}), dict):
        errs.append("scope must be an object of key → value")
    elif o.get("scope"):
        o["scope"] = {r.scope_key(k): str(v).strip() for k, v in o["scope"].items() if str(v).strip()}
    try:
        if k == "law":
            tree = X.parse(str(o.get("expr", "")))
            if tree[0] != "rel" or tree[1] != "==":
                raise X.ExprError("a law must be an equation  symbol = expression")
            if tree[2][0] != "sym":
                raise X.ExprError("the left side of a law must be the single symbol it defines")
            _known(tree, r)
            X.dimension(tree, r.dim_of, r.op_sig, notes)
            o["canonical"] = X.text(tree)
            o["defines"] = tree[2][1]
            o["inputs"] = [s for s in X.symbols(tree[3]) if s != o["defines"]]
            o["operators"] = [c for c in X.calls(tree) if c in r.operators]
            if o["defines"] in X.symbols(tree[3]):
                raise X.ExprError("a law may not define a symbol in terms of itself")
        elif k == "constraint":
            tree = X.parse(str(o.get("expr", "")))
            if tree[0] != "rel" or tree[1] in ("==", "!="):
                raise X.ExprError("a constraint must be an inequality (<=, >=, <, >)")
            _known(tree, r)
            sides = [tree[2], tree[3]]
            syms = [s for s in sides if s[0] == "sym"]
            nums = [s for s in sides if s[0] == "num" or (s[0] == "neg" and s[1][0] == "num")]
            o["canonical"] = X.text(tree)
            if len(syms) == 1 and len(nums) == 1:  # a bound: symbol vs number (the unit belongs to the number)
                f, ud = r.unit(o.get("unit", ""))
                sd = r.dim_of(syms[0][1])
                if not sd.any and sd != ud:
                    raise X.ExprError(f"unit {o.get('unit')!r} has dimension {ud}, symbol {syms[0][1]} has {sd}")
                o["symbol"], o["form"] = syms[0][1], "bound"
            else:  # a general condition between quantities, e.g. max(EPE) < tol: numbers in it are dimensionless
                if nums and o.get("unit"):
                    raise X.ExprError("a general condition carries no unit: compare quantities, or one symbol with one number")
                X.dimension(tree, r.dim_of, r.op_sig, notes)
                if not X.symbols(tree):
                    raise X.ExprError("a constraint must involve at least one quantity")
                o["symbol"], o["form"] = X.symbols(tree)[0], "condition"
        elif k == "value":
            s = o.get("symbol")
            if s not in r.symbols:
                raise X.ExprError(f"unknown symbol {s!r}")
            try:
                v = float(o.get("value"))
            except (TypeError, ValueError):
                raise X.ExprError(f"value must be a number, got {o.get('value')!r}")
            f, ud = r.unit(o.get("unit", ""))
            sd = r.dim_of(s)
            if not sd.any and sd != ud:
                raise X.ExprError(f"unit {o.get('unit')!r} has dimension {ud}, symbol {s} has {sd}")
            kd = r.kind(s)
            if kd.get("positive") and v <= 0:
                raise X.ExprError(f"{s} is a positive quantity, got {v}")
            rng = kd.get("range")
            if rng and not (rng[0] <= v * f <= rng[1]):
                raise X.ExprError(f"{s} = {v} {o.get('unit', '')} is outside the plausible range {rng}")
            o["value"] = v
            o["si"] = v * f
        elif k == "effect":
            p = o.get("predicate")
            spec = r.predicates.get(p)
            if spec is None:
                raise X.ExprError(f"unknown predicate {p!r} (one of {sorted(r.predicates)})")
            if spec.get("derived_only") and o.get("source") != "derived":
                raise X.ExprError(f"{p} is computed by the engine, not asserted")
            args = list(o.get("args") or [])
            if len(args) != len(spec["args"]):
                raise X.ExprError(f"{p} takes {len(spec['args'])} arguments, got {len(args)}")
            for want, a in zip(spec["args"], args):
                if want == "quantity" and a not in r.symbols:
                    raise X.ExprError(f"argument {a!r} of {p} must be a registry quantity (symbol)")
                if not isinstance(a, str) or not a:
                    raise X.ExprError(f"argument {a!r} of {p} must be a name")
            if len(set(args)) < len(args) and p not in ("equivalent_to",):
                raise X.ExprError(f"{p}({', '.join(args)}): an object cannot relate to itself")
        elif k == "rule":
            from .rules import check_rule
            errs += check_rule(o, r)
    except X.ExprError as e:
        errs.append(str(e))
    # evidence: every asserted object cites the source; derived objects carry a proof instead
    if k != "rule" and o.get("source") != "derived":
        ev = [e for e in (o.get("evidence") or []) if isinstance(e, dict)]
        if require_evidence and not ev:
            errs.append("no evidence: cite the source (path, lines, verbatim quote)")
        if kb is not None and ev:
            from ..cards import verify_evidence
            # measured evidence (a simulation probe) is checked for completeness, not against a text
            checked = [(dict(e, check="measured") if _measured_ok(e) else dict(e, check="missing"))
                       if e.get("kind") == "simulation" else verify_evidence(kb, e, text_cache) for e in ev]
            o["evidence"] = checked
            good = [e for e in checked if e.get("check") in GOOD_EVIDENCE]
            if require_evidence and not good:
                bad = ", ".join(f"{e.get('path')}:{e.get('lines')} ({e.get('check')})" for e in checked)
                errs.append(f"evidence not found in the source: {bad}")
            elif any(e.get("check") == "fuzzy" for e in checked):
                notes.append("some evidence matches only approximately — check it")
            if good and any(e.get("check") in ("missing", "no_source") for e in checked):
                # one citation is real, another is not: accepted on the real one, but the false one is reported
                notes.append("evidence not found for: " + ", ".join(f"{e.get('path')}:{e.get('lines')}" for e in checked
                                                                   if e.get("check") in ("missing", "no_source")))
    if k == "derived" and not o.get("proof"):
        errs.append("a derived object needs a proof")
    return {"ok": not errs, "errors": errs, "notes": notes, "object": o}


def _same_meaning(a: str, b: str) -> bool:
    """Conservative: labels mean the same when their content words overlap substantially."""
    import re as _re
    stop = {"the", "a", "an", "of", "for", "in", "at", "to", "and", "or", "as", "by", "is"}
    wa = {w for w in _re.findall(r"[a-z0-9]+", a.lower()) if w not in stop}
    wb = {w for w in _re.findall(r"[a-z0-9]+", b.lower()) if w not in stop}
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    return len(wa & wb) / len(wa | wb) >= 0.5


def _known(tree, r: Registry):
    for s in X.symbols(tree):
        if s not in r.symbols:
            near = r.resolve(s)
            raise X.ExprError(f"unknown symbol {s!r}" + (f" (did you mean {near!r}?)" if near else
                                                         " — use a registry symbol or declare it under new_symbols"))
    for c in X.calls(tree):
        if c not in X.BUILTINS and c not in r.operators:
            raise X.ExprError(f"unknown operator {c!r} — declare it under new_operators")


# ------------------------------------------------------------------------------------------ store

def load_all(kb: KB, status: str | tuple | None = None, kind: str | None = None) -> list[dict]:
    d = _dir(kb)
    out = []
    if not d.exists():
        return out
    want = (status,) if isinstance(status, str) else status
    for p in sorted(d.glob("*.json")):
        try:
            o = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if want and o.get("status") not in want:
            continue
        if kind and o.get("kind") != kind:
            continue
        out.append(o)
    return out


def get(kb: KB, oid: str) -> dict | None:
    p = _dir(kb) / f"{oid}.json"
    if not re.fullmatch(r"[a-z]{3}-[0-9a-f]{10}", oid or "") or not p.exists():
        return None
    return json.loads(p.read_text("utf-8"))


def save(kb: KB, o: dict) -> dict:
    _dir(kb).mkdir(parents=True, exist_ok=True)
    atomic_write(_dir(kb) / f"{o['id']}.json", json.dumps(o, ensure_ascii=False, indent=1))
    return o


def admit(kb: KB, raw: dict, by: str, source: str = "human", status: str = "proposed",
          reg: Registry | None = None, text_cache: dict | None = None) -> dict:
    """Validate and store. Same content as an existing object → evidence is merged into it (no duplicate).
    Returns {ok, errors, notes, object, merged}."""
    reg = reg or Registry.load(kb)
    raw = {**raw, "source": raw.get("source") or source}
    v = validate(raw, reg, kb, text_cache=text_cache)
    if not v["ok"]:
        return {**v, "merged": False}
    o = v["object"]
    o["id"] = make_id(o)
    cur = get(kb, o["id"])
    if cur:
        seen = {(e.get("path"), e.get("found_lines") or e.get("lines")) for e in cur.get("evidence", [])}
        added = [e for e in o.get("evidence", []) if (e.get("path"), e.get("found_lines") or e.get("lines")) not in seen]
        if added:
            cur["evidence"] = cur.get("evidence", []) + added
            cur.setdefault("history", []).append({"at": _now(), "by": by, "action": "evidence", "n": len(added)})
            save(kb, cur)
        return {**v, "object": cur, "merged": True}
    o.update({"status": status, "by": by, "at": _now(),
              "history": [{"at": _now(), "by": by, "action": "created", "status": status}]})
    if v["notes"]:
        o["check_notes"] = v["notes"]
    save(kb, o)
    return {**v, "object": o, "merged": False}


def decide(kb: KB, oid: str, by: str, decision: str, note: str = "") -> dict:
    """Human review: approve / reject. Approving an object that brings new vocabulary adds it to the registry."""
    o = get(kb, oid)
    if o is None:
        raise KeyError(oid)
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be approve or reject")
    if decision == "approve":
        reg = Registry.load(kb)
        v = validate(o, reg, kb)  # re-validate against the current registry and sources
        if not v["ok"]:
            raise ValueError("no longer valid: " + "; ".join(v["errors"]))
        from .registry import add
        for name, spec in (o.get("new_symbols") or {}).items():
            if name not in reg.symbols:
                add(kb, "symbols", name, spec)
        for name, spec in (o.get("new_operators") or {}).items():
            if name not in reg.operators:
                add(kb, "operators", name, spec)
    o["status"] = "approved" if decision == "approve" else "rejected"
    o.setdefault("history", []).append({"at": _now(), "by": by, "action": decision, "note": note})
    save(kb, o)
    return o


__all__ = ["KINDS", "validate", "admit", "decide", "load_all", "get", "save", "make_id", "compatible",
           "merge_scope", "scope_key"]
