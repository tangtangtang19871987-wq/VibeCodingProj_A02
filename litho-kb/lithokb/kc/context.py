"""Computed knowledge for a question: what the engine can derive about the quantities a question mentions.

Used by the ASK graph (node "compute", between read and answer) and by the retrieve tool. Only approved objects.
Every item carries its derivation and the source quotes of the objects it rests on, so the answer can cite text
(the verifier checks quotes against sources, as for any other evidence).
"""
from __future__ import annotations

import json
import re
import threading

from ..store import KB
from . import objects as O

_CACHE: dict = {}
_LOCK = threading.Lock()
_GRAD = re.compile(r"\u68af\u5ea6|\u5bfc\u6570|\u94fe\u5f0f|gradient|derivative|chain rule", re.I)  # Chinese: gradient, derivative, chain rule
_TRADE = re.compile(r"\u6743\u8861|\u6298\u4e2d|\u51b2\u7a81|\u4ee3\u4ef7|trade-?off|conflict|at the expense|versus|\bvs\b", re.I)  # trade-off, compromise, conflict, cost


def _stamp(kb: KB) -> str:
    d = kb.root / "compute"
    parts = []
    for sub in ("objects", "registry.json"):
        p = d / sub
        if p.exists():
            parts.append(f"{sub}:{p.stat().st_mtime_ns}:{len(list(p.glob('*'))) if p.is_dir() else p.stat().st_size}")
    return "|".join(parts)


def engine(kb: KB):
    """Approved-only engine and its reasoning result, cached per state of compute/."""
    from .engine import Engine
    st = _stamp(kb)
    with _LOCK:
        ent = _CACHE.get(str(kb.root))
        if ent and ent[0] == st:
            return ent[1], ent[2]
    e = Engine(kb)
    r = e.reason() if e.objects else {"derived": [], "tradeoffs": [], "pending": [], "blocked": [], "conflicts": []}
    with _LOCK:
        _CACHE[str(kb.root)] = (st, e, r)
    return e, r


def _ev(o: dict) -> list[dict]:
    return [{"path": e.get("path"), "lines": e.get("found_lines") or e.get("lines"), "quote": e.get("quote", "")}
            for e in (o.get("evidence") or []) if e.get("check") in O.GOOD_EVIDENCE][:1]


def for_question(kb: KB, question: str, limit_chars: int = 3500) -> dict:
    """{symbols, items, text}; empty when nothing approved concerns the question."""
    if not (kb.root / "compute" / "objects").exists():
        return {"symbols": [], "items": [], "text": ""}
    e, r = engine(kb)
    if not e.objects:
        return {"symbols": [], "items": [], "text": ""}
    mentioned = [s for s in e.reg.mentions(question)]
    used = {s for o in e.objects.values() for s in [o.get("defines"), o.get("symbol")] + list(o.get("inputs", []))
            + list(o.get("args", [])) if s}
    syms = [s for s in mentioned if s in used]
    if not syms:
        return {"symbols": mentioned, "items": [], "text": ""}
    items = []
    # numbers in the question bound to quantities ("NA = 0.55", "k1 0.3", "lambda 13.5 nm") and a scope named in
    # it ("EUV") → evaluate the other mentioned quantities, the way a calculator would
    binds, scope = bindings_from(e, question), scope_from(e, question)
    if binds:
        for t in [s for s in syms if s not in binds and any(l_["defines"] == s or s in l_["inputs"] for l_ in e.laws)]:
            try:
                ev_ = e.evaluate(t, binds, scope)
            except Exception:  # noqa: BLE001 — not computable from what is given
                continue
            items.append({"kind": "evaluation", "id": f"{t}=?", "text": f"{t} = {ev_['value']} {ev_['unit']} for "
                          + ", ".join(f"{k} = {v[0]:g} {v[1]}".strip() for k, v in binds.items())
                          + (f" in {json.dumps(scope, ensure_ascii=False)}" if scope else "") + " — steps: "
                          + "; ".join(f"{x['symbol']} = {x['value']} {x['unit']}".strip() + (f" ({x['solved']})" if x.get("solved") else "")
                                      for x in ev_["steps"]), "rests_on": ev_["used"]})
    for law in e.laws:
        if law["defines"] in syms or set(law["inputs"]) & set(syms):
            items.append({"kind": "law", "id": law["id"], "text": f"law {law['canonical']}", "scope": law.get("scope", {}),
                          "evidence": _ev(law)})
    for v in e.values:
        if v["symbol"] in syms:
            items.append({"kind": "value", "id": v["id"], "text": f"value {v['symbol']} = {v['value']:g} {v.get('unit', '')}",
                          "scope": v.get("scope", {}), "evidence": _ev(v)})
    for x in syms:
        for y in syms:
            if x != y:
                s = e.sensitivity(y, x)
                if s.get("sign") in ("+", "-"):
                    items.append({"kind": "sensitivity", "id": f"d{y}/d{x}",
                                  "text": f"{s['derivative']} (sign {s['sign']}" + (f"; {s['reading']}" if s.get("reading") else "")
                                  + f"; computed from {s['expression']})", "rests_on": s["laws"]})
    want_trade = bool(_TRADE.search(question)) or len(syms) >= 2
    for t in r.get("tradeoffs", []):
        X_, Y_, P_ = t["args"]
        if want_trade and ({X_, Y_, P_} & set(syms)):
            items.append({"kind": "trade-off", "id": t["id"],
                          "text": f"trade-off: raising {P_} improves {X_} but worsens {Y_} (derived by rules from "
                                  + ", ".join(t["proof"]["premises"]) + ")", "rests_on": t["support"]})
    if _GRAD.search(question):
        for y in [s for s in syms if any(l_["defines"] == s for l_ in e.laws)] or ["F"]:
            for x in ("m",):
                c = e.chain(y, x)
                # gaps: inputs of y's laws that no approved law connects to x — the chain cannot be computed there
                # (weights and coefficients — dimensionless kinds — are parameters, not part of the dataflow)
                seen_gap = set()
                for law in [l_ for l_ in e.laws if l_["defines"] == y]:
                    for u in law["inputs"]:
                        kind = e.reg.symbols.get(u, {}).get("kind")
                        if u == x or u in seen_gap or kind in ("weight", "factor", "ratio") or e.chain(u, x).get("paths"):
                            continue
                        seen_gap.add(u)
                        items.append({"kind": "gap", "id": f"gap {u}<-{x}", "text": f"no approved law expresses {u} in "
                                      f"terms of {x}: the part of d{y}/d{x} that goes through {u} cannot be computed from "
                                      "formal knowledge (the sources describe it in prose; read them)"})
                if c.get("paths"):
                    items.append({"kind": "chain", "id": f"chain {y}<-{x}", "text": f"{c['chain']}  ({' -> '.join(c['path'])}); "
                                  + "; ".join(f"{f['factor']} = {f['value']}" for f in c["factors"]), "rests_on": [f["law"] for f in c["factors"]]})
    cons = e.consistency()
    for c in cons["contradict"]:
        if set(re.findall(r"\w+", c["atom"])) & set(syms):
            items.append({"kind": "warning", "id": c["atom"], "text": f"a stated effect {c['atom']} contradicts the formulas "
                          f"({c.get('derivative')}) — do not repeat it"})
    for c in e.constraints:
        if c["symbol"] in syms:
            items.append({"kind": "constraint", "id": c["id"], "text": f"constraint {c['canonical']} {c.get('unit', '')}",
                          "scope": c.get("scope", {}), "evidence": _ev(c)})
    # attach the source quotes of the objects each derived item rests on
    for it in items:
        if it.get("rests_on") and not it.get("evidence"):
            it["evidence"] = [ev for oid in it["rests_on"][:3] if oid in e.objects for ev in _ev(e.objects[oid])][:3]
    lines, total = [], 0
    for i, it in enumerate(items, 1):
        sc = f" [scope {json.dumps(it['scope'], ensure_ascii=False)}]" if it.get("scope") else ""
        src = "; ".join(f'{ev["path"]} lines {ev["lines"]}: "{ev["quote"][:120]}"' for ev in it.get("evidence", []))
        ln = f"[kc{i}] {it['text']}{sc}" + (f"\n      source: {src}" if src else "")
        if total + len(ln) > limit_chars:
            break
        lines.append(ln)
        total += len(ln)
    text = ""
    if lines:
        text = ("<computed note=\"derived deterministically by the knowledge engine from approved formal knowledge "
                "(formulas, values, effects, rules). Use it where it answers the question; cite the source quotes "
                "given with each item as evidence.\">\n" + "\n".join(lines) + "\n</computed>")
    return {"symbols": syms, "items": items[:len(lines)], "text": text}


_NUM = r"(-?\d+(?:\.\d+)?)\s*(nm|um|\u03bcm|mm|deg|\u00b0|%|mJ/cm2)?"


def bindings_from(e, question: str) -> dict:
    """{symbol: (number, unit)} for "alias [=|:|is|\u4e3a|\u662f|\u53d6] number [unit]" in the question."""
    out = {}
    q = question.replace("\uff1d", "=").replace("\uff1a", ":")
    for name, spec in e.reg.symbols.items():
        for a in sorted([name] + list(spec.get("aliases", [])), key=len, reverse=True):
            if len(a) < 2 and a != name:
                continue
            pat = (rf"(?<![A-Za-z0-9_]){re.escape(a)}(?![A-Za-z0-9_])" if re.fullmatch(r"[\w.\-]+", a, re.A) else re.escape(a))
            m = re.search(pat + r"\s*(?:=|:|is|\u4e3a|\u662f|\u53d6|\u7b49\u4e8e)?\s*" + _NUM, q, re.I)
            if m:
                unit = m.group(2) or ""
                unit = {"\u00b0": "deg"}.get(unit, unit)
                try:
                    e._inp({name: [float(m.group(1)), unit]})
                except Exception:  # noqa: BLE001 — wrong or missing unit for this quantity: not a binding
                    continue
                out[name] = (float(m.group(1)), unit)
                break
    return out


def scope_from(e, question: str) -> dict:
    """A scope value named in the question ("EUV", "ArF") that approved values use."""
    vals = {}
    for o in e.values:
        for k, v in (o.get("scope") or {}).items():
            vals.setdefault(str(v), k)
    for v in sorted(vals, key=len, reverse=True):
        if len(v) >= 2 and re.search(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])", question, re.I):
            return {vals[v]: v}
    return {}


__all__ = ["for_question", "engine", "bindings_from", "scope_from"]
