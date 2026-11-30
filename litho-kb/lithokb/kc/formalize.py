"""Formalisation: source text → candidate computable objects → strict validation → review queue.

The language model reads only the sections that carry formulas, values or constraints (evidence forms detected
deterministically) and proposes objects in the registry's vocabulary. Every proposal goes through
objects.validate(): grammar, known symbols / operators / predicates / units, dimensional consistency, argument
types, vocabulary-growth rules, and a verbatim quote in the cited lines. Rejected proposals are sent back once
with the exact errors (LangGraph FORMALIZE graph: generate → check → validate → correct → validate); what is
still invalid is recorded as a finding and never enters the store. Accepted objects are *proposed*: a human
approves them before they take part in computation.

Read first, then write; several independent readings (after "The Format Tax", 2026, and VeriMed, 2026):

  read    the model first explains every formula, value, constraint and effect in plain language — directions
          rewritten step by step as "when X increases, Y …", letters mapped to meanings, requirements told apart
          from typical values and thresholds. No JSON in this pass: format instructions measurably degrade reasoning.
  write   a second call turns the text plus those notes into objects (JSON).
  agree   the read → write pipeline runs K times independently (default 3). Each object records its agreement
          ("3/3", "2/3", "1/3"). Objects proposed by a majority are `confirmed`; objects only a minority proposed
          are kept as unconfirmed — the readings differ mostly in WHAT they pick, so silence is not disagreement
          (measured: 97 of 121 distinct objects appeared in one reading of three). A CONFLICT on the same target —
          opposite directions for the same pair of quantities, different values for the same symbol and scope —
          is the ambiguity signal (VeriMed): all variants are kept, flagged `ambiguous`, for a reviewer.
          Agreement is not correctness: a misreading the model makes consistently survives a vote (measured:
          one sentence misread 3/3 without the reading pass), which is why the reading pass comes first and the
          engine's consistency check follows.

Cached per (document sha, registry fingerprint, prompt version, samples, two-pass).
"""
from __future__ import annotations

import hashlib
import json

from .. import sources as S
from ..flows import generate, mark
from ..store import KB, atomic_write, now
from . import objects as O
from .registry import Registry

PROMPT_VERSION = "lkb-formalize/4"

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


READ_SYSTEM = """[[LKB:READ]] You read technical text carefully BEFORE anything is formalised. Write plain-language \
notes, no JSON. One numbered note per formula, value, constraint, and per statement of how one quantity affects
another; cite its line number(s).

- Formula: what each letter means HERE (the same letter can mean different things in different places), and
  which registry symbol it corresponds to, if any.
- Value: the quantity, number, unit, and whether it is a measured/typical value, a requirement (must be <= / >=),
  a detection threshold, a range ("0.5-1 nm"), or an illustrative example.
- Effect: rewrite it step by step in terms of the quantities' VALUES until you reach the form
  "when X increases, Y increases" or "when X increases, Y decreases". Resolve words such as shortening, lowering,
  reducing, improving, better explicitly. Example: "shortening the wavelength improves resolution" →
  improving resolution means a SMALLER resolution limit R; shortening the wavelength means a SMALLER lambda;
  so smaller lambda gives smaller R → when lambda increases, R increases. Say if the text only states
  that X matters, without a direction.
- Say when a statement is restricted to a technology, node, process or tool.
Only what the text states."""


def _cache(kb: KB, sha: str, fp: str, samples: int = 1, two_pass: bool = False):
    h = hashlib.sha256(f"{sha}|{fp}|{PROMPT_VERSION}|{samples}|{two_pass}".encode()).hexdigest()[:24]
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
        k, tp = self.settings()
        done = [p for p in docs if _cache(self.kb, meta[p]["sha256"], fp, k, tp).exists()]
        objs = O.load_all(self.kb)
        by = {}
        for o in objs:
            by.setdefault(o["status"], {}).setdefault(o["kind"], 0)
            by[o["status"]][o["kind"]] += 1
        return {"registry": fp, "documents": len(docs), "formalized": len(done),
                "pending": sorted(set(docs) - set(done)), "objects": by}

    def settings(self, samples: int | None = None, two_pass: bool | None = None) -> tuple[int, bool]:
        kc = self.kb.config.get("kc", {})
        k = int(samples if samples is not None else kc.get("samples", 3))
        tp = bool(two_pass if two_pass is not None else kc.get("two_pass", True))
        return max(1, k), tp

    def run(self, actor: str, cfg: dict, paths: list[str] | None = None, force: bool = False, limit: int = 0,
            samples: int | None = None, two_pass: bool | None = None) -> dict:
        from ..compiler import new_run_id
        k, tp = self.settings(samples, two_pass)
        meta = S.meta_ro(self.kb)
        fp = Registry.load(self.kb).fingerprint()
        todo = paths or [p for p in S.list_md_by_policy(self.kb, "compile")
                         if force or not _cache(self.kb, meta[p]["sha256"], fp, k, tp).exists()]
        if limit:
            todo = todo[:limit]
        report = {"documents": len(todo), "samples": k, "two_pass": tp, "done": [], "failed": [], "skipped": [],
                  "cost_usd": 0.0, "accepted": 0, "merged": 0, "ambiguous": 0, "unconfirmed": 0, "rejected": 0}
        for p in todo:
            secs = candidate_sections(self.kb, p, meta)
            if not secs:
                report["skipped"].append(p)
                atomic_write(_cache(self.kb, meta[p]["sha256"], fp, k, tp),
                             json.dumps({"path": p, "objects": [], "skipped": True}))
                continue
            rid = new_run_id()
            run = {"id": rid, "kind": "formalize", "by": actor, "started": now(), "status": "running",
                   "backend": cfg["backend"], "prompt_version": PROMPT_VERSION, "sources": [p], "samples": k,
                   "two_pass": tp, "source_shas": {p: meta[p]["sha256"]}, "timeline": [], "registry": fp, "findings": []}
            try:
                reg = Registry.load(self.kb)
                lines = S.read_text(self.kb, p).splitlines()
                blocks = []
                for a, b, t in secs:
                    num = "\n".join(f"{i:5d}|{lines[i - 1]}" for i in range(a, min(b, len(lines)) + 1))
                    blocks.append(f'<section title="{t}" lines="{a}-{b}">\n{num}\n</section>')
                doc = f"<document path=\"{p}\">\n" + "\n".join(blocks) + "\n</document>"
                tc: dict = {}
                per_sample, rejected_all = [], []
                for si in range(k):
                    valid, rejected = self._one_reading(run, cfg, reg, doc, p, si, tp, tc)
                    per_sample.append(valid)
                    rejected_all += rejected
                accepted, ambiguous, unconfirmed = self._agree(per_sample, k)
                mark(run, "formalize", "agree", samples=k, confirmed=len(accepted), ambiguous=len(ambiguous),
                     unconfirmed=len(unconfirmed))
                stored = []
                for o in accepted + unconfirmed + ambiguous:
                    r = O.admit(self.kb, o, actor, source="extracted", text_cache=tc)
                    if r["ok"]:
                        stored.append({**r["object"], "_merged": r["merged"]})
                        if r["merged"] and (o.get("agreement") or o.get("ambiguous")):  # keep the newest agreement info
                            cur = O.get(self.kb, r["object"]["id"])
                            for key in ("agreement", "confirmed", "ambiguous", "variants"):
                                if key in o:
                                    cur[key] = o[key]
                            O.save(self.kb, cur)
                run["findings"] = [{"rejected": r["raw"], "errors": r["errors"], "sample": r["sample"]} for r in rejected_all]
                rec = {"path": p, "sha": meta[p]["sha256"], "registry": fp, "run": rid, "at": now(), "samples": k,
                       "two_pass": tp, "objects": [a["id"] for a in stored],
                       "ambiguous": [a["id"] for a in stored if a.get("ambiguous")],
                       "unconfirmed": [_summary(o) for o in unconfirmed], "rejected": run["findings"]}
                atomic_write(_cache(self.kb, meta[p]["sha256"], fp, k, tp), json.dumps(rec, ensure_ascii=False, indent=1))
                n_amb = sum(1 for a in stored if a.get("ambiguous"))
                n_unc = sum(1 for a in stored if not a.get("ambiguous") and not a.get("confirmed", True))
                run.update(status="done", confirmed=len(stored) - n_amb - n_unc, unconfirmed=n_unc, ambiguous=n_amb,
                           rejected=len(rejected_all))
                report["done"].append({"path": p, "confirmed": len(stored) - n_amb - n_unc, "unconfirmed": n_unc,
                                       "ambiguous": n_amb, "rejected": len(rejected_all)})
                report["accepted"] += sum(1 for a in stored if not a.get("_merged") and not a.get("ambiguous"))
                report["merged"] += sum(1 for a in stored if a.get("_merged"))
                report["ambiguous"] += n_amb
                report["unconfirmed"] += n_unc
                report["rejected"] += len(rejected_all)
            except Exception as e:  # noqa: BLE001 — one document never stops the batch
                run.update(status="failed", error=f"{type(e).__name__}: {e}")
                report["failed"].append({"path": p, "error": run["error"]})
            run["finished"] = now()
            self.comp._save_run(run)
            report["cost_usd"] += run.get("cost_usd", 0) or 0
        report["cost_usd"] = round(report["cost_usd"], 6)
        self.kb.event(actor, "kc.formalize", "", documents=len(todo), accepted=report["accepted"],
                      ambiguous=report["ambiguous"], rejected=report["rejected"])
        return report

    def _one_reading(self, run, cfg, reg, doc, path, si, two_pass, tc):
        """One independent read → write pass; returns (validated objects, rejected proposals)."""
        from ..ask import parse_response_obj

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

        pre = f"s{si + 1}-"
        user = f"# REGISTRY\n{registry_text(reg)}\n\n{doc}"
        if two_pass:
            notes = self.comp.llm_step(run, cfg, READ_SYSTEM, f"# REGISTRY SYMBOLS\n{registry_text(reg)}\n\n{doc}",
                                       prefix=pre + "read-").text
            mark(run, "formalize", "read", sample=si + 1, chars=len(notes))
            user += ("\n\n# Your reading notes (from a first, careful pass; follow them — quotes must still be "
                     "copied verbatim from the document lines)\n" + notes[:12000])
        objs, res, _ = generate(comp=self.comp, run=run, cfg=cfg, system=SYSTEM, user=user, max_attempts=2,
                                graph="formalize", check=check, prefix=pre,
                                correction=lambda e: f"\n\n# Correction\nNot usable ({e[:160]}). Return the JSON object.")
        run["model"] = res.model
        valid, rejected = self._validate_all(objs, path, reg, tc)
        mark(run, "formalize", "validate", sample=si + 1, valid=len(valid), rejected=len(rejected))
        if rejected:  # one correction round with the exact validation errors
            fix = "\n\n# Validation errors\nThese objects were REJECTED by the schema. Return corrected versions " \
                  "of them only (or leave out what the text does not support):\n" + \
                  "\n".join(f"- {json.dumps(r['raw'], ensure_ascii=False)[:400]}\n  errors: {'; '.join(r['errors'])}"
                            for r in rejected[:20])
            mark(run, "formalize", "correct", sample=si + 1, n=len(rejected))
            res2 = self.comp.llm_step(run, cfg, SYSTEM, user + fix, prefix=pre + "fix-")
            try:
                objs2 = check(res2)
            except ValueError:
                objs2 = []
            v2, rejected = self._validate_all(objs2, path, reg, tc)
            valid += v2
        for r in rejected:
            r["sample"] = si + 1
        return valid, rejected

    def _validate_all(self, objs, path, reg, tc):
        valid, rejected = [], []
        for raw in objs or []:
            if not isinstance(raw, dict):
                continue
            o = {k: v for k, v in raw.items() if k not in ("lines", "quote")}
            o["evidence"] = [{"path": path, "lines": _lines(raw.get("lines")), "quote": str(raw.get("quote", ""))}]
            if o.get("new_symbols"):  # keep only the vocabulary this object uses
                used = set(_names(o))
                o["new_symbols"] = {k: v for k, v in o["new_symbols"].items() if k in used}
                o["new_operators"] = {k: v for k, v in (o.get("new_operators") or {}).items() if k in used}
            o["source"] = "extracted"
            v = O.validate(o, reg, self.kb, text_cache=tc)
            if v["ok"]:
                valid.append(v["object"])
            else:
                rejected.append({"raw": raw, "errors": v["errors"]})
        return valid, rejected

    @staticmethod
    def _agree(per_sample: list[list[dict]], k: int):
        """Agreement over independent readings. Returns (confirmed, ambiguous variants, unconfirmed)."""
        need = k // 2 + 1
        groups: dict = {}  # agreement key → {"objs": [...], "samples": set()}
        for si, objs in enumerate(per_sample):
            for o in objs:
                key = _agree_key(o)
                g = groups.setdefault(key, {"objs": [], "samples": set()})
                g["objs"].append(o)
                g["samples"].add(si)
        # targets on which readings can CONFLICT: monotone effects on the same unordered pair; values of the
        # same symbol in the same scope
        targets: dict = {}
        for key, g in groups.items():
            o = g["objs"][0]
            t = None
            if o["kind"] == "effect" and o["predicate"] in ("increases", "decreases"):
                t = ("effect", frozenset(o["args"]), O.scope_key(o.get("scope")))
            elif o["kind"] == "value":
                t = ("value", o["symbol"], O.scope_key(o.get("scope")))
            if t:
                targets.setdefault(t, []).append(key)
        disputed = {}
        for keys in targets.values():
            if len(keys) > 1:
                for key in keys:
                    disputed[key] = keys
        confirmed, ambiguous, unconfirmed = [], [], []
        for key, g in groups.items():
            o = _merge(g["objs"])
            n = len(g["samples"])
            o["agreement"] = f"{n}/{k}"
            o["confirmed"] = n >= need
            if key in disputed:
                o["ambiguous"] = True
                o["variants"] = [{"object": _summary(groups[x]["objs"][0]), "readings": len(groups[x]["samples"])}
                                 for x in disputed[key]]
                ambiguous.append(o)
            elif n >= need:
                confirmed.append(o)
            else:
                unconfirmed.append(o)
        return confirmed, ambiguous, unconfirmed

def _agree_key(o: dict) -> str:
    """Identity of an object's meaning across readings: canonical expressions (laws compared after SymPy
    simplification of lhs - rhs, so reordered terms agree), SI values, effects by predicate and argument order."""
    k = o["kind"]
    sc = O.scope_key(o.get("scope"))
    if k == "law":
        try:
            from . import expr as X
            S_ = X.sp()
            t = X.parse(o["canonical"])
            sym = lambda n: S_.Symbol(n)  # noqa: E731
            diff = S_.simplify(X.to_sympy(t[3], sym) - S_.Symbol(o["defines"]))
            return json.dumps(["law", o["defines"], S_.srepr(diff), sc])
        except Exception:  # noqa: BLE001
            return json.dumps(["law", o.get("canonical"), sc])
    if k == "value":
        return json.dumps(["value", o["symbol"], float(f"{o.get('si', o['value']):.6g}"), sc])
    if k == "effect":
        return json.dumps(["effect", o["predicate"], list(o["args"]), bool(o.get("negated")), sc])
    if k == "constraint":
        return json.dumps(["constraint", o.get("canonical"), o.get("unit", ""), sc])
    return json.dumps([k, o.get("name") or json.dumps([o.get("when"), o.get("then")]), sc])


def _merge(objs: list[dict]) -> dict:
    """One object from the agreeing readings: the first one, with the evidence of all (deduplicated)."""
    o = json.loads(json.dumps(objs[0], ensure_ascii=False))
    seen, ev = set(), []
    for x in objs:
        for e in x.get("evidence", []):
            key = (e.get("path"), e.get("found_lines") or e.get("lines"))
            if key not in seen:
                seen.add(key)
                ev.append(e)
    o["evidence"] = ev
    return o


def _summary(o: dict) -> str:
    if o["kind"] == "effect":
        return ("not " if o.get("negated") else "") + f"{o['predicate']}({', '.join(o['args'])})"
    if o["kind"] == "value":
        return f"{o['symbol']} = {o['value']:g} {o.get('unit', '')}".strip()
    return f"{o.get('canonical') or o.get('expr')} {o.get('unit', '')}".strip()


__all__ = ["Formalizer", "PROMPT_VERSION", "SYSTEM", "READ_SYSTEM", "registry_text", "candidate_sections"]
