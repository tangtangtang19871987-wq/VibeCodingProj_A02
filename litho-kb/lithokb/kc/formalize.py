"""Formalisation: source text → candidate computable objects → strict validation → review queue.

The language model reads only the sections that carry formulas, values or constraints (evidence forms detected
deterministically) and proposes objects in the registry's vocabulary. Every proposal goes through
objects.validate(): grammar, known symbols / operators / predicates / units, dimensional consistency, argument
types, vocabulary-growth rules, and a verbatim quote in the cited lines. Rejected proposals are sent back once
with the exact errors (LangGraph FORMALIZE graph: generate → check → validate → correct → validate); what is
still invalid is recorded as a finding and never enters the store. Accepted objects are *proposed*: a human
approves them before they take part in computation.

Cached per (document sha, registry fingerprint, prompt version): re-running only processes changed documents.
"""
from __future__ import annotations

import hashlib
import json

from .. import sources as S
from ..flows import generate, mark
from ..store import KB, atomic_write, now
from . import objects as O
from .registry import Registry

PROMPT_VERSION = "lkb-formalize/3"

SYSTEM = """[[LKB:FORMALIZE]] You turn technical text into COMPUTABLE knowledge objects for a symbolic engine. \
Only what the text states; never add physics from memory.

Object kinds (JSON):
- law: {"kind":"law","expr":"R = k1 * lambda / NA"}  an equation; the LEFT side is the single symbol it defines.
- value: {"kind":"value","symbol":"lambda","value":13.5,"unit":"nm","scope":{"technology":"EUV"}}
- effect: {"kind":"effect","predicate":"decreases","args":["NA","DOF"]}  a stated monotone or structural relation;
  add "negated": true when the text explicitly DENIES it.
- constraint: {"kind":"constraint","expr":"spacing >= 40","unit":"nm"}  one symbol compared with one number.
Effects take arguments in the order [cause, effect]: decreases(NA, DOF) = "raising NA lowers DOF". Never write the
quantity that is being explained first. Effects are about a symbol's VALUE, not about "better": when a symbol is a quantity where smaller is better
(a resolution limit R, an error, a cost), "improves resolution" means DECREASES R. A constraint is a requirement
that must hold; detection thresholds ("flag a hotspot when EPE > 10 nm"), typical values and examples are not
constraints (write a value, or skip it).
Every object also has "lines" (the line numbers it comes from) and "quote" (VERBATIM text copied from those lines,
the formula line itself for a law). Optional "scope" only when the text restricts validity (technology, node,
tool, process), optional "note".

Expression grammar (strict): names, numbers, + - * / ^, parentheses, functions sqrt exp log sin cos tan abs sigmoid
min max, sum(...) for a sum over evaluation points / pixels, and registry operators such as Image(m). Write every
multiplication with * (no implicit products), powers with ^, Greek letters as names (lambda, theta, sigma).

Vocabulary: use the registry symbols below (by name). The same letter can mean different things — map by MEANING
(the regularisation coefficient written "lambda" in a cost function is reg_weight, not the wavelength). A quantity
the registry lacks may be declared in "new_symbols": {"name": {"kind": "<registry kind>", "label": "...",
"aliases": ["English", "Chinese"]}}; an opaque function (a model, a simulator step) in "new_operators":
{"Name": {"inputs": ["kind", ...], "output": "kind", "label": "..."}}. Never declare a new symbol for something
the registry already has (check the aliases). Skip variables of pseudo-code and purely illustrative numbers.

Reply with JSON only: {"objects":[...]}  (an empty list is a fine answer)."""


def _cache(kb: KB, sha: str, fp: str):
    h = hashlib.sha256(f"{sha}|{fp}|{PROMPT_VERSION}".encode()).hexdigest()[:24]
    return kb.root / "compiled" / "kc" / f"{h}.json"


def registry_text(reg: Registry) -> str:
    k = ", ".join(f"{n} [{v.get('dim')}]" for n, v in reg.data["kinds"].items())
    s = "\n".join(f"- {n}: {v['kind']} — {v.get('label', '')}" + (f" (aliases: {', '.join(v.get('aliases', [])[:4])})"
                                                                    if v.get("aliases") else "")
                  for n, v in reg.symbols.items())
    o = "\n".join(f"- {n}({', '.join(v['inputs'])}) -> {v['output']} — {v.get('label', '')}" for n, v in reg.operators.items())
    p = "\n".join(f"- {n}({', '.join(v['args'])})" + (f" — {v['label']}" if v.get("label") else "")
                  for n, v in reg.predicates.items() if not v.get("derived_only"))
    u = ", ".join(reg.data["units"])
    sk = ", ".join(reg.data.get("scope_keys", {}))
    return f"## Kinds\n{k}\n\n## Symbols\n{s}\n\n## Operators\n{o}\n\n## Predicates for effects (argument order matters: [cause, effect])\n{p}\n\n## Units\n{u}\n\n## Scope keys (use these names)\n{sk}"


def candidate_sections(kb: KB, path: str, meta: dict, budget: int = 24000) -> list[tuple[int, int, str]]:
    """(start, end, title) of sections whose own text carries a formula, value or constraint."""
    from ..pageindex import doc_tree, own_lines
    tree = doc_tree(kb, path, meta)
    out = []

    def walk(nodes):
        for nd in nodes:
            if {"formula", "value", "constraint"} & set(nd.get("types", [])):
                a, b = own_lines(nd)
                out.append((a, b, nd["title"]))
            walk(nd.get("children", []))
    walk(tree["nodes"])
    total, picked = 0, []
    for a, b, t in out:
        if total + (b - a + 1) * 80 > budget and picked:
            break
        picked.append((a, b, t))
        total += (b - a + 1) * 80
    return picked


def _lines(v) -> str:
    """"12", "12-14", [12], [12, 14], 12 → "a-b" (observed: models write line lists)."""
    if isinstance(v, (list, tuple)):
        nums = [int(x) for x in v if str(x).strip().isdigit()]
        return f"{min(nums)}-{max(nums)}" if nums else ""
    return str(v or "")


def _names(o: dict) -> list[str]:
    from . import expr as X
    out = [o.get("symbol", "")] + list(o.get("args") or [])
    try:
        if o.get("expr"):
            t = X.parse(str(o["expr"]))
            out += X.symbols(t) + X.calls(t)
    except X.ExprError:
        pass
    return [x for x in out if x]


class Formalizer:
    def __init__(self, kb: KB, comp):
        self.kb, self.comp = kb, comp

    def status(self) -> dict:
        reg = Registry.load(self.kb)
        fp = reg.fingerprint()
        meta = S.meta_ro(self.kb)
        docs = S.list_md_by_policy(self.kb, "compile")
        done = [p for p in docs if _cache(self.kb, meta[p]["sha256"], fp).exists()]
        objs = O.load_all(self.kb)
        by = {}
        for o in objs:
            by.setdefault(o["status"], {}).setdefault(o["kind"], 0)
            by[o["status"]][o["kind"]] += 1
        return {"registry": fp, "documents": len(docs), "formalized": len(done),
                "pending": sorted(set(docs) - set(done)), "objects": by}

    def run(self, actor: str, cfg: dict, paths: list[str] | None = None, force: bool = False, limit: int = 0) -> dict:
        from ..ask import parse_response_obj
        from ..compiler import new_run_id
        meta = S.meta_ro(self.kb)
        fp = Registry.load(self.kb).fingerprint()
        todo = paths or [p for p in S.list_md_by_policy(self.kb, "compile")
                         if force or not _cache(self.kb, meta[p]["sha256"], fp).exists()]
        if limit:
            todo = todo[:limit]
        report = {"documents": len(todo), "done": [], "failed": [], "skipped": [], "cost_usd": 0.0,
                  "accepted": 0, "merged": 0, "rejected": 0}
        for p in todo:
            secs = candidate_sections(self.kb, p, meta)
            if not secs:
                report["skipped"].append(p)
                atomic_write(_cache(self.kb, meta[p]["sha256"], fp), json.dumps({"path": p, "objects": [], "skipped": True}))
                continue
            rid = new_run_id()
            run = {"id": rid, "kind": "formalize", "by": actor, "started": now(), "status": "running",
                   "backend": cfg["backend"], "prompt_version": PROMPT_VERSION, "sources": [p],
                   "source_shas": {p: meta[p]["sha256"]}, "timeline": [], "registry": fp, "findings": []}
            try:
                reg = Registry.load(self.kb)
                lines = S.read_text(self.kb, p).splitlines()
                blocks = []
                for a, b, t in secs:
                    num = "\n".join(f"{i:5d}|{lines[i - 1]}" for i in range(a, min(b, len(lines)) + 1))
                    blocks.append(f'<section title="{t}" lines="{a}-{b}">\n{num}\n</section>')
                user = f"# REGISTRY\n{registry_text(reg)}\n\n<document path=\"{p}\">\n" + "\n".join(blocks) + "\n</document>"

                def check(res):
                    d = parse_response_obj(res.text)
                    objs = d.get("objects")
                    if not isinstance(objs, list):
                        raise ValueError("expected {\"objects\": [...]}")
                    # observed: vocabulary declared once at the top level instead of inside each object
                    for key in ("new_symbols", "new_operators"):
                        top = d.get(key)
                        if isinstance(top, dict) and top:
                            for o in objs:
                                if isinstance(o, dict):
                                    o[key] = {**top, **(o.get(key) or {})}
                    return objs

                objs, res, _ = generate(comp=self.comp, run=run, cfg=cfg, system=SYSTEM, user=user, max_attempts=2,
                                        graph="formalize", check=check,
                                        correction=lambda e: f"\n\n# Correction\nNot usable ({e[:160]}). Return the JSON object.")
                run["model"] = res.model
                tc: dict = {}
                accepted, rejected = self._admit_all(objs, p, actor, tc)
                mark(run, "formalize", "validate", accepted=len(accepted), rejected=len(rejected))
                if rejected:  # one correction round with the exact validation errors
                    fix = "\n\n# Validation errors\nThese objects were REJECTED by the schema. Return corrected versions " \
                          "of them only (or leave out what the text does not support):\n" + \
                          "\n".join(f"- {json.dumps(r['raw'], ensure_ascii=False)[:400]}\n  errors: {'; '.join(r['errors'])}"
                                    for r in rejected[:20])
                    mark(run, "formalize", "correct", n=len(rejected))
                    res2 = self.comp.llm_step(run, cfg, SYSTEM, user + fix, prefix="fix-")
                    try:
                        objs2 = check(res2)
                    except ValueError:
                        objs2 = []
                    acc2, rej2 = self._admit_all(objs2, p, actor, tc)
                    mark(run, "formalize", "validate", accepted=len(acc2), rejected=len(rej2), round=2)
                    accepted += acc2
                    rejected = rej2
                run["findings"] = [{"rejected": r["raw"], "errors": r["errors"]} for r in rejected]
                rec = {"path": p, "sha": meta[p]["sha256"], "registry": fp, "run": rid, "at": now(),
                       "objects": [a["id"] for a in accepted], "rejected": run["findings"]}
                atomic_write(_cache(self.kb, meta[p]["sha256"], fp), json.dumps(rec, ensure_ascii=False, indent=1))
                run.update(status="done", accepted=len(accepted), rejected=len(rejected))
                report["done"].append({"path": p, "accepted": len(accepted), "rejected": len(rejected)})
                report["accepted"] += sum(1 for a in accepted if not a.get("_merged"))
                report["merged"] += sum(1 for a in accepted if a.get("_merged"))
                report["rejected"] += len(rejected)
            except Exception as e:  # noqa: BLE001 — one document never stops the batch
                run.update(status="failed", error=f"{type(e).__name__}: {e}")
                report["failed"].append({"path": p, "error": run["error"]})
            run["finished"] = now()
            self.comp._save_run(run)
            report["cost_usd"] += run.get("cost_usd", 0) or 0
        report["cost_usd"] = round(report["cost_usd"], 6)
        self.kb.event(actor, "kc.formalize", "", documents=len(todo), accepted=report["accepted"],
                      rejected=report["rejected"])
        return report

    def _admit_all(self, objs, path, actor, tc):
        accepted, rejected = [], []
        for raw in objs:
            if not isinstance(raw, dict):
                continue
            o = {k: v for k, v in raw.items() if k not in ("lines", "quote")}
            o["evidence"] = [{"path": path, "lines": _lines(raw.get("lines")), "quote": str(raw.get("quote", ""))}]
            if o.get("new_symbols"):  # keep only the vocabulary this object uses
                used = set(_names(o))
                o["new_symbols"] = {k: v for k, v in o["new_symbols"].items() if k in used}
                o["new_operators"] = {k: v for k, v in (o.get("new_operators") or {}).items() if k in used}
            o["source"] = "extracted"
            r = O.admit(self.kb, o, actor, source="extracted", text_cache=tc)
            if r["ok"]:
                accepted.append({**r["object"], "_merged": r["merged"]})
            else:
                rejected.append({"raw": raw, "errors": r["errors"]})
        return accepted, rejected


__all__ = ["Formalizer", "PROMPT_VERSION", "SYSTEM", "registry_text", "candidate_sections"]
