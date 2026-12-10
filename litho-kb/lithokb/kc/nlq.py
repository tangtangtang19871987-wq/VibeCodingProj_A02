"""Natural language → IR queries → deterministic answer, or abstention.

The language model is only a translator. It reads the question and the vocabulary, reasons in prose first, and
ends with a few queries in the engine's language (Evaluate, Ratio, Solve, D, TradeOffs, Check, …) — or with
ABSTAIN when the question cannot be computed from the approved knowledge. The queries run in the engine; the
answer is assembled from their results by code (value, unit, steps, laws, values and their scopes, source quotes),
so a number in the answer was computed, never written by the model. If no query runs, the system abstains and
says why (a missing value, an unknown quantity) instead of guessing; a result outside the quantity's physical range
is reported as infeasible.

Reason first, format last (the "Format Tax" finding): the query block comes after free reasoning in the same reply.
"""
from __future__ import annotations

import re

from .engine import Engine
from .lang import run as run_query

PROMPT_VERSION = "lkb-nlq/1"

SYSTEM = """[[LKB:NLQ]] You translate a question into queries for a symbolic knowledge engine. You never compute \
an answer yourself; the engine computes from approved knowledge.

Query language (one query per line):
  Evaluate[Q, {X -> 0.55, Y -> 13.5 nm}, {technology -> EUV}]   value of Q; the engine finds laws and approved values
                                                                (in the scope given) for whatever is not bound
  Ratio[Q, {X -> 0.55}, {X -> 0.33}]                             Q(first bindings) / Q(second bindings); use it for
                                                                "how many times", "by what factor", "what fraction":
                                                                the NEW situation first, the ORIGINAL second
  Ratio[Q, {technology -> EUV}, {technology -> ArF}]             a scope inside a binding set applies to that side
  Solve[Q]                                                       the laws rearranged for Q (symbolic)
  D[Q, X]                                                        sensitivity of Q to X: derivative, sign, elasticity
  TradeOffs[X]                                                   trade-offs that go through X
  Check[{X -> 35 nm}, {node -> 7nm}]                             constraints satisfied / violated
  Laws[Q]                                                        approved laws involving Q
Write the query language exactly as shown, in English (Evaluate, Ratio, QUERIES, ABSTAIN), whatever the language of the
question. Use the symbol NAMES listed below (not aliases), numbers with units where the quantity has a dimension, and the
scope keys and values listed with the approved values. For "what X is needed so that Y = …", use Evaluate[X, {Y -> …}].

Write your reasoning first in plain language: which quantities the question asks for, which are given, which law
or value the engine will need. Then end your reply with exactly one of:
QUERIES:
<one to four queries, one per line>
or
ABSTAIN: <why the question cannot be computed from this vocabulary and these values>"""


def vocabulary(e: Engine, limit: int = 6000) -> str:
    used = set()
    for o in e.objects.values():
        used |= {o.get("defines"), o.get("symbol")} | set(o.get("inputs", [])) | set(o.get("args", []))
    rows = []
    for n, s in e.reg.symbols.items():
        if n in used:
            rows.append(f"- {n}: {s.get('label', '')} [{s['kind']}] aliases: {', '.join(s.get('aliases', [])[:5])}")
    laws = [f"- {law['canonical']}" + (f"  scope {law.get('scope')}" if law.get("scope") else "") for law in e.laws]
    vals = [f"- {v['symbol']} = {v['value']:g} {v.get('unit', '')} scope {v.get('scope') or {}}" for v in e.values]
    txt = ("## Symbols\n" + "\n".join(rows) + "\n\n## Approved laws\n" + "\n".join(laws) +
           "\n\n## Approved values (with scopes)\n" + "\n".join(vals))
    return txt[:limit]


# observed: with a Chinese question the model translated the query language itself ("\u8bc4\u4f30[R, ...]", "\u67e5\u8be2\uff1a")
_ZH_HEADS = {"\u8bc4\u4f30": "Evaluate", "\u8ba1\u7b97": "Evaluate", "\u6c42\u503c": "Evaluate", "\u6bd4\u503c": "Ratio",
             "\u6bd4\u7387": "Ratio", "\u6c42\u89e3": "Solve", "\u5bfc\u6570": "D", "\u654f\u611f\u5ea6": "D",
             "\u6743\u8861": "TradeOffs", "\u68c0\u67e5": "Check", "\u5b9a\u5f8b": "Laws"}
_ZH_MARKS = {"\u67e5\u8be2": "QUERIES", "\u653e\u5f03": "ABSTAIN", "\u62d2\u7b54": "ABSTAIN"}


def _normalise(text: str) -> str:
    for zh, en in _ZH_MARKS.items():
        text = re.sub(zh + r"\s*[:\uff1a]", en + ":", text)
    for zh, en in _ZH_HEADS.items():
        text = re.sub(r"(^|\n)\s*" + zh + r"\s*\[", r"\1" + en + "[", text)
    return text


def parse_reply(text: str) -> tuple[list[str], str]:
    """(queries, abstain reason) from the model's reply (plain text as asked, or a JSON object: observed when the
    provider enforced JSON mode)."""
    t = _normalise((text or "").strip())
    text = t
    if t.startswith("{") or t.startswith("```"):
        try:
            import json
            d = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", t))
            qs = d.get("queries") or d.get("QUERIES") or []
            qs = [qs] if isinstance(qs, str) else qs
            qs = [ln.strip() for q in qs for ln in str(q).splitlines() if re.match(r"^[A-Z][A-Za-z]*\[", ln.strip())]
            if qs:
                return qs[:4], ""
            why = d.get("abstain") or d.get("ABSTAIN") or d.get("reason") or ""
            return [], str(why)[:300] or "no queries in the reply"
        except ValueError:
            pass
    m = re.search(r"ABSTAIN\s*:\s*(.+)", text or "", re.S)
    q = re.search(r"QUERIES\s*:\s*\n(.+)", text or "", re.S)
    if q and (not m or q.start() > m.start()):
        lines = [ln.strip().strip("`").strip() for ln in q.group(1).splitlines()]
        return [ln for ln in lines if re.match(r"^[A-Z][A-Za-z]*\[", ln)][:4], ""
    if m:
        return [], m.group(1).strip().splitlines()[0][:300]
    return [], "no queries in the reply"


def _numbers(results: list[dict]) -> list[float]:
    out = []
    for x in results:
        r = x["result"]
        if r.get("infeasible"):
            out.append(float("nan"))
        elif r.get("head") == "Evaluate":
            out.append(round(r["si"], 12))
        elif r.get("head") == "Ratio":
            out.append(round(r["ratio"], 9))
        elif r.get("head") == "D" and r.get("elasticity") is not None:
            out.append(round(r["elasticity"], 6))
    return out


def _agree(n1: list[float], n2: list[float]) -> bool:
    """Two independent translations agree when every number of one is (within 0.1 %) a number of the other."""
    def has(xs, y):
        return any((x != x and y != y) or (x == x and y == y and abs(x - y) <= 1e-3 * max(abs(x), abs(y), 1e-30))
                   for x in xs)
    return bool(n1) and bool(n2) and all(has(n2, a) for a in n1) and all(has(n1, b) for b in n2)


def answer(kb, comp, run: dict, cfg: dict, question: str, engine: Engine | None = None, samples: int = 2) -> dict:
    """{status: computed | abstained, queries, results, answer_md, reason}.

    The question is translated `samples` times independently. The engine guarantees that a query is computed
    correctly, not that the question was translated correctly (observed: a ratio written the wrong way round gave
    1.45 instead of 0.69). When the independent translations compute different numbers, the system abstains and
    shows both — a disagreement of translations is the ambiguity signal (VeriMed, 2026)."""
    e = engine or Engine(kb)
    if not e.objects:
        return {"status": "abstained", "reason": "no approved formal knowledge", "queries": [], "results": []}
    runs = [_one(comp, run, cfg, e, question, i) for i in range(max(1, samples))]
    first = runs[0]
    if samples > 1:
        computed = [r for r in runs if r["status"] == "computed"]
        if len(computed) == len(runs):
            nums = [_numbers(r["results"]) for r in computed]
            if not all(_agree(nums[0], n) for n in nums[1:]):
                return {"status": "abstained", "reason": "independent translations of the question compute different "
                        "results — the question is ambiguous for this vocabulary",
                        "queries": [q for r in runs for q in r["queries"]], "variants": [
                            {"queries": r["queries"], "answer_md": r["answer_md"]} for r in runs], "results": []}
        elif computed:  # one translation computed, another abstained: report the abstention (no silent guess)
            return {"status": "abstained", "reason": "translations disagree on whether the question is computable: "
                    + "; ".join(r.get("reason", "") for r in runs if r["status"] != "computed")[:300],
                    "queries": [q for r in runs for q in r["queries"]], "results": []}
    return first


def _one(comp, run, cfg, e: Engine, question: str, i: int) -> dict:
    # free reasoning, then the query block: no JSON mode for this call (format instructions hurt reasoning)
    res = comp.llm_step(run, {**cfg, "json_mode": False}, SYSTEM, f"{vocabulary(e)}\n\n<question>{question}</question>",
                        prefix=f"nlq{i + 1}-" if i else "nlq-")
    queries, why = parse_reply(res.text)
    results, errors = [], []
    for q in queries:
        try:
            results.append({"query": q, "result": run_query(e, q)})
        except Exception as ex:  # noqa: BLE001 — a query that does not run is an error to report, not to hide
            errors.append({"query": q, "error": str(ex)[:300]})
    if not results:
        return {"status": "abstained", "reason": why or "; ".join(x["error"] for x in errors) or "nothing computable",
                "queries": queries, "errors": errors, "results": []}
    return {"status": "computed", "queries": queries, "errors": errors, "results": results,
            "answer_md": verbalize(e, results)}


def verbalize(e: Engine, results: list[dict]) -> str:
    """The answer, assembled by code from the engine's results (numbers are never written by the model)."""
    out = []
    for r in results:
        x = r["result"]
        h = x.get("head")
        if h == "Evaluate":
            if x.get("infeasible"):
                out.append(f"**{x['target']}**: no feasible value — {x['infeasible']}.")
            else:
                out.append(f"**{x['target']} = {x['value']:g} {x['unit']}**" + (f" (scope {x['scope']})" if x.get("scope") else ""))
            for s in x["steps"]:
                src = ""
                if s.get("object") and s["object"] in e.objects:
                    ev = (e.objects[s["object"]].get("evidence") or [{}])[0]
                    src = f" — {ev.get('path')}:{ev.get('found_lines') or ev.get('lines')} \"{(ev.get('quote') or '')[:60]}\""
                if s["step"] == "law":
                    out.append(f"  - from {s['law']}: {s['solved']} → {s['value']:g} {s['unit']}{src}")
                elif s["step"] == "value":
                    out.append(f"  - {s['symbol']} = {s['value']:g} {s['unit']} (approved value, scope {s.get('scope')}){src}")
                else:
                    out.append(f"  - {s['symbol']} = {s['value']:g} {s['unit']} (given)")
        elif h == "Ratio":
            out.append(f"**{x['target']} ratio = {x['ratio']:.4g}** ({x['a']} vs {x['b']}), from {x['expression']}")
        elif h == "D":
            out.append(f"**{x.get('derivative', x.get('reason', ''))}** — sign {x.get('sign')}" +
                       (f"; {x['reading']}" if x.get("reading") else "") + f" (from {x.get('expression', '')})")
        elif h == "Solve":
            out += [f"- {s['solution']} (from {s['from']})" for s in x["solutions"]]
        elif h == "TradeOffs":
            out += [f"- raising {t['args'][2]} improves {t['args'][0]} but worsens {t['args'][1]}" for t in x["tradeoffs"]] or ["- no trade-off derived"]
        elif h == "Check":
            out += [f"- {c['expr']} {c.get('unit', '')}: {c['status']}" for c in x["results"]]
        else:
            out.append(f"- {r['query']}: computed")
    return "\n".join(out)


_INFEASIBLE = re.compile(r"\u4e0d\u53ef\u80fd|\u4e0d\u53ef\u884c|\u65e0\u6cd5\u5b9e\u73b0|\u65e0\u6cd5\u901a\u8fc7|\u8d85\u8fc7|\u8d85\u51fa|"
                         r"\u8fdc\u8d85|\u7269\u7406\u6781\u9650|\u4e0d\u73b0\u5b9e|impossible|infeasible|not feasible|exceed|beyond",
                         re.I)  # Chinese: impossible, infeasible, cannot be achieved, exceeds, far beyond, physical limit, unrealistic


def cross_check(answer_text: str, nlq_result: dict) -> dict:
    """Compare a model-written answer with the engine's independent computation.

    verified      a number in the answer equals (within 1 %) a number the engine computed, or both say infeasible
    disagrees     the engine computed, the answer does not contain its result — flag for review (measured on 47
                  computational questions: the plain answers' only 2 errors were both flagged; 3 false alarms)
    not_computed  the engine abstained: nothing to compare (the answer stands on its evidence alone)"""
    if not nlq_result or nlq_result.get("status") != "computed":
        return {"status": "not_computed", "reason": (nlq_result or {}).get("reason", "")}
    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", (answer_text or "").replace(",", ""))]
    expected, infeasible = [], []
    for x in nlq_result["results"]:
        r = x["result"]
        if r.get("infeasible"):
            infeasible.append(r["infeasible"])
        elif r.get("head") == "Evaluate":
            expected.append(r["value"])
        elif r.get("head") == "Ratio":
            expected.append(r["ratio"])
    if infeasible and not expected:
        ok = bool(_INFEASIBLE.search(answer_text or ""))
        return {"status": "verified" if ok else "disagrees", "engine": "; ".join(infeasible)}
    if not expected:
        return {"status": "not_computed", "reason": "no numeric result to compare"}

    def near(a):
        return any(abs(v - a) <= 0.01 * abs(a) + 1e-12 for n in nums for v in (n, n / 100.0, n * 100.0)) if a else False
    hits = [a for a in expected if near(a)]
    return {"status": "verified" if hits else "disagrees", "engine": nlq_result.get("answer_md", "")[:600],
            "expected": expected}


__all__ = ["answer", "parse_reply", "verbalize", "vocabulary", "cross_check", "SYSTEM", "PROMPT_VERSION"]
