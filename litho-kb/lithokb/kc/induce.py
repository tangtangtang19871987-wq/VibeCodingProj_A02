"""Domain-pack induction: the vocabulary of a new domain from its own documents, with little human work.

A domain pack is the part of the registry that is specific to a field: its quantities (symbols with kind,
dimension, aliases in every language the corpus uses), its operators (models mapping one quantity or field to
another), the direction in which a quantity is better (objectives) and extra kinds. The core — dimensions,
units, predicates with their reasoning properties, scope keys — is domain-independent and shipped.

  read     the model reads formula-, value- and constraint-bearing sections and writes plain notes: quantities,
           letters and their meanings (one letter used for two quantities is noted), units, synonyms, models,
           what is better smaller or larger
  write    a second call turns the notes into a pack proposal (JSON), each entry with a verbatim quote
  gate     deterministic validation: identifiers, kinds and dimensions, the registry's collision rules (a name or
           alias may not name two things), operator signatures, objectives on known symbols, quotes verified
           against the source; entries from different batches that name the same quantity are merged (aliases
           united), true conflicts are reported
  review   the proposal is a file; a reviewer approves it as a whole or edits it — the induced pack is then
           <kb>/compute/packs/<name>.json and `kc.pack` selects it

The point is measurable: the induced lithography pack can be compared with the hand-written one, and the same
pipeline runs unchanged on another domain.
"""
from __future__ import annotations

import json
import re
import time

from .. import sources as S
from ..flows import generate, mark
from ..store import KB, atomic_write, now
from .expr import Dim, ExprError
from .registry import Registry, _alias_key

PROMPT_VERSION = "lkb-induce/1"

READ_SYSTEM = """[[LKB:INDUCE-READ]] You are building the VOCABULARY of a technical domain from its documents, \
before anything is formalised. Write plain-language notes (no JSON), citing line numbers:

1. QUANTITIES: every physical or engineering quantity the text uses in formulas, values or constraints: its meaning,
   its unit, its dimension (length L, time T, mass M, energy E, relative intensity I, or dimensionless), every name
   and abbreviation and letter used for it, in every language of the text. Note when one letter is used for two
   different quantities (for example lambda as a wavelength and lambda as a regularisation weight).
2. OPERATORS / MODELS: functions that map one quantity or field to another (an imaging model, a resist model...),
   with input and output.
3. OBJECTIVES: which quantities are better when smaller, which when larger, according to the text.
4. CONDITIONS: technologies, process nodes, tools, regimes that restrict validity.
Only what the text supports."""

WRITE_SYSTEM = """[[LKB:INDUCE]] Turn the documents and your reading notes into a DOMAIN PACK for a symbolic engine.

Reply with JSON only:
{"kinds": {"<kind>": {"dim": "L | T^-1 | E/L^2 | 1 | *", "label": "..."}},
 "symbols": {"<name>": {"kind": "<kind>", "label": "...", "aliases": ["...", "..."],
                        "evidence": {"lines": "12", "quote": "verbatim text from that line", "path": "<doc path>"}}},
 "operators": {"<Name>": {"inputs": ["<kind>"], "output": "<kind>", "label": "...",
                          "evidence": {"lines": "...", "quote": "...", "path": "..."}}},
 "objectives": {"<symbol name>": "minimize | maximize"}}

Rules:
- Names are short ASCII identifiers (letters, digits, underscore): the conventional symbol where one exists
  (NA, DOF, lambda, k1, EPE), otherwise a readable snake_case name. One name per quantity; a letter that means two
  quantities gets two names (lambda for the wavelength, reg_weight for a regularisation weight).
- "aliases": every other way the documents refer to the quantity: letters with subscripts (k₁), Greek letters (λ),
  abbreviations, and the words in EVERY language of the documents.
- "kinds": use the core kinds listed below; add a kind only when none fits, with its dimension.
- Operators start with an upper-case letter; their inputs and output are kinds.
- Each symbol and operator cites one verbatim quote (path, line numbers) where it is used or defined.
- Objectives only where the text says or clearly implies that smaller or larger is better."""


def _dir(kb: KB):
    return kb.root / "compute" / "packs"


def core_text(reg: Registry) -> str:
    k = "\n".join(f"- {n} [{v.get('dim')}] {v.get('label', '')}" for n, v in reg.data["kinds"].items())
    return f"## Core kinds\n{k}\n\n## Units\n{', '.join(reg.data['units'])}"


def _batches(kb: KB, paths, budget: int):
    from .formalize import candidate_sections
    meta = S.meta_ro(kb)
    cur, size, out = [], 0, []
    for p in paths:
        lines = S.read_text(kb, p).splitlines()
        for a, b, t in candidate_sections(kb, p, meta):
            num = "\n".join(f"{i:5d}|{lines[i - 1]}" for i in range(a, min(b, len(lines)) + 1))
            block = f'<section path="{p}" title="{t}" lines="{a}-{b}">\n{num}\n</section>'
            if size + len(block) > budget and cur:
                out.append(cur)
                cur, size = [], 0
            cur.append(block)
            size += len(block)
    if cur:
        out.append(cur)
    return out


class Inducer:
    def __init__(self, kb: KB, comp):
        self.kb, self.comp = kb, comp

    def run(self, actor: str, cfg: dict, name: str = "induced", paths: list[str] | None = None,
            batch_chars: int = 20000, limit_batches: int = 0) -> dict:
        from ..ask import parse_response_obj
        from ..cards import verify_evidence
        from ..compiler import new_run_id
        core = Registry.load(self.kb, pack="core")
        paths = paths or S.list_md_by_policy(self.kb, "compile")
        batches = _batches(self.kb, paths, batch_chars)
        if limit_batches:
            batches = batches[:limit_batches]
        rid = new_run_id()
        run = {"id": rid, "kind": "induce", "by": actor, "started": now(), "status": "running", "backend": cfg["backend"],
               "prompt_version": PROMPT_VERSION, "sources": paths, "timeline": [], "batches": len(batches)}
        raw_parts = []
        try:
            for bi, blocks in enumerate(batches, 1):
                doc = "\n".join(blocks)
                notes = self.comp.llm_step(run, cfg, READ_SYSTEM, f"{core_text(core)}\n\n<documents>\n{doc}\n</documents>",
                                           prefix=f"b{bi}-read-").text
                mark(run, "induce", "read", batch=bi, chars=len(notes))
                user = (f"{core_text(core)}\n\n<documents>\n{doc}\n</documents>\n\n# Your reading notes\n{notes[:14000]}")

                def check(res):
                    d = parse_response_obj(res.text)
                    if not isinstance(d.get("symbols"), dict):
                        raise ValueError("expected {\"symbols\": {...}, ...}")
                    return d
                d, res, _ = generate(comp=self.comp, run=run, cfg=cfg, system=WRITE_SYSTEM, user=user, max_attempts=2,
                                     graph="induce", check=check, prefix=f"b{bi}-",
                                     correction=lambda e: f"\n\n# Correction\nNot usable ({e[:160]}). Return the JSON object.")
                mark(run, "induce", "write", batch=bi, symbols=len(d.get("symbols") or {}))
                raw_parts.append(d)
            pack, report = merge_and_validate(self.kb, core, raw_parts, verify_evidence)
            pack.update({"name": name, "description": f"Induced from {len(paths)} document(s) ({len(batches)} batches)",
                         "induced": {"run": rid, "at": now(), "by": actor, "prompt_version": PROMPT_VERSION}})
            _dir(self.kb).mkdir(parents=True, exist_ok=True)
            prop = _dir(self.kb) / f"proposal-{name}-{time.strftime('%Y%m%dT%H%M%S')}.json"
            atomic_write(prop, json.dumps({"status": "proposed", "pack": pack, "report": report}, ensure_ascii=False, indent=1))
            run.update(status="done", proposal=prop.name, **{k: v for k, v in report.items() if isinstance(v, int)})
        except Exception as e:  # noqa: BLE001
            run.update(status="failed", error=f"{type(e).__name__}: {e}")
            report, prop = {"error": run["error"]}, None
        run["finished"] = now()
        self.comp._save_run(run)
        return {"run": rid, "proposal": prop.name if prop else None, "status": run["status"],
                "cost_usd": run.get("cost_usd"), **report}


def merge_and_validate(kb: KB, core: Registry, parts: list[dict], verify_evidence) -> tuple[dict, dict]:
    """Union of the batches' proposals through the registry's growth rules."""
    kinds, symbols, operators, objectives = {}, {}, {}, {}
    rep = {"symbols_proposed": 0, "symbols_accepted": 0, "merged_aliases": 0, "rejected": [], "unverified": 0,
           "operators_accepted": 0, "kinds_added": 0}
    tc: dict = {}
    for d in parts:
        for kn, spec in (d.get("kinds") or {}).items():
            if isinstance(spec, str):  # observed: {"kind": "E/A/T"} instead of {"kind": {"dim": ...}}
                spec = {"dim": spec}
            if not isinstance(spec, dict):
                continue
            if kn in core.data["kinds"] or kn in kinds or not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", str(kn)):
                continue
            try:
                Dim.parse(str((spec or {}).get("dim", "*")))
            except (ExprError, ValueError, TypeError):
                rep["rejected"].append({"kind": kn, "error": "unparsable dimension"})
                continue
            kinds[kn] = {"dim": str(spec.get("dim", "*")), "label": str(spec.get("label", ""))[:80]}
            rep["kinds_added"] += 1
    reg = Registry({**core.data, "kinds": {**core.data["kinds"], **kinds}})
    for d in parts:
        for name, spec in (d.get("symbols") or {}).items():
            rep["symbols_proposed"] += 1
            if not isinstance(spec, dict):
                continue
            spec = {"kind": str(spec.get("kind", "")), "label": str(spec.get("label", ""))[:120],
                    "aliases": [str(a)[:40] for a in (spec.get("aliases") or []) if str(a).strip()][:16],
                    "evidence": spec.get("evidence") if isinstance(spec.get("evidence"), dict) else None}
            spec["aliases"] = [a for a in dict.fromkeys(spec["aliases"]) if _alias_key(a) != _alias_key(name)]
            hit = reg.resolve(name) or next((reg.resolve(a) for a in spec["aliases"] if reg.resolve(a)), None)
            if hit and hit in symbols and symbols[hit]["kind"] == spec["kind"]:
                # the same quantity named in another batch: unite aliases (only ones not naming something else)
                new = [a for a in [name] + spec["aliases"] if reg.resolve(a) in (None, hit) and _alias_key(a) != _alias_key(hit)]
                before = len(symbols[hit]["aliases"])
                symbols[hit]["aliases"] = list(dict.fromkeys(symbols[hit]["aliases"] + new))[:24]
                rep["merged_aliases"] += len(symbols[hit]["aliases"]) - before
                reg = reg.with_additions({hit: symbols[hit]})
                continue
            errs = reg.check_new_symbol(name, spec)
            if errs:
                # drop only the aliases that collide; keep the symbol if its own name is free
                bad = {a for a in spec["aliases"] if reg.resolve(a) not in (None, name)}
                spec["aliases"] = [a for a in spec["aliases"] if a not in bad]
                errs = reg.check_new_symbol(name, spec)
            if errs:
                rep["rejected"].append({"symbol": name, "errors": errs[:2]})
                continue
            ev = spec.pop("evidence")
            if ev and ev.get("path"):
                chk = verify_evidence(kb, {"path": ev.get("path"), "lines": str(ev.get("lines", "")),
                                           "quote": str(ev.get("quote", ""))}, tc)
                spec["evidence"] = {k: chk.get(k) for k in ("path", "lines", "quote", "check")}
                if chk.get("check") not in ("exact", "elided", "moved"):
                    rep["unverified"] += 1
            else:
                rep["unverified"] += 1
            symbols[name] = spec
            reg = reg.with_additions({name: spec})
            rep["symbols_accepted"] += 1
    for d in parts:
        for name, spec in (d.get("operators") or {}).items():
            if not isinstance(spec, dict) or name in operators:
                continue
            spec = {"inputs": [str(k) for k in spec.get("inputs") or []], "output": str(spec.get("output", "")),
                    "label": str(spec.get("label", ""))[:120]}
            errs = reg.check_new_operator(name, spec)
            if errs:
                rep["rejected"].append({"operator": name, "errors": errs[:2]})
                continue
            operators[name] = spec
            reg = reg.with_additions(operators={name: spec})
            rep["operators_accepted"] += 1
        for sym, direction in (d.get("objectives") or {}).items():
            s2 = sym if sym in symbols else reg.resolve(sym)
            if s2 in symbols and direction in ("minimize", "maximize"):
                if objectives.get(s2, direction) != direction:
                    rep["rejected"].append({"objective": s2, "error": "batches disagree"})
                    objectives.pop(s2, None)
                    continue
                objectives[s2] = direction
    return {"kinds": kinds, "symbols": symbols, "operators": operators, "objectives": objectives}, rep


def approve(kb: KB, proposal_file: str, actor: str) -> dict:
    """Install a proposal as <kb>/compute/packs/<name>.json and select it (config kc.pack)."""
    p = _dir(kb) / proposal_file
    rec = json.loads(p.read_text("utf-8"))
    pack = rec["pack"]
    atomic_write(_dir(kb) / f"{pack['name']}.json", json.dumps(pack, ensure_ascii=False, indent=1))
    rec.update(status="approved", approved_by=actor, approved_at=now())
    atomic_write(p, json.dumps(rec, ensure_ascii=False, indent=1))
    cfgp = kb.root / "config.json"
    cfg = json.loads(cfgp.read_text("utf-8"))
    cfg.setdefault("kc", {})["pack"] = pack["name"]
    atomic_write(cfgp, json.dumps(cfg, ensure_ascii=False, indent=1))
    kb.event(actor, "kc.pack.approve", pack["name"], symbols=len(pack["symbols"]))
    return {"pack": pack["name"], "symbols": len(pack["symbols"]), "operators": len(pack["operators"])}


__all__ = ["Inducer", "approve", "merge_and_validate", "PROMPT_VERSION"]
