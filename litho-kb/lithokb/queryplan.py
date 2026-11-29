"""Query planning: split a question into aspects, each with bilingual search vocabulary.

Why: the evaluation showed that the largest loss is *section recall* (0.59), and the cause is vocabulary, not
reasoning. Questions say "cost term" / "optimizer"; the sources say "objective function" / "optimization
algorithm". Lexical search (no vectors, by design) cannot bridge that, and the navigator, guided by the
question's wording, kept reading the two documents whose titles name the technique asked about (ILT) while the
OPC and SMO lectures, which hold the same mathematics, were never opened.

How: one short LLM call (stage "navigate") turns the question into 2–5 aspects — the distinct things an answer
must cover — with search terms in Chinese and English, the wording documents are likely to use, and closely
related techniques. Each aspect is searched separately (BM25 over section title + summary + text); the results
are shown to the navigator grouped by aspect, and after navigation every aspect that has none of its top
sections in the reading list gets its best section added (bounded). The plan is cached per question and model,
so repeated questions and evaluation repeats cost nothing and behave identically.
"""
from __future__ import annotations

import hashlib
import json
import re

from .store import KB, atomic_write

PROMPT_VERSION = "lkb-plan/1"

SYSTEM = """[[LKB:PLAN]] You plan retrieval for a question over a collection of technical documents. Search is \
lexical (an index over section titles, summaries and text; no vectors), so the right words matter.

Split the question into 2-5 aspects: the distinct things a complete answer must cover. For each aspect give 4-10 \
search terms: the question's own words, their synonyms and the wording a textbook would use, in BOTH Chinese and \
English (for example: cost term / \u4ee3\u4ef7\u9879 / \u4ee3\u4ef7\u51fd\u6570 / \u76ee\u6807\u51fd\u6570 / objective / penalty / \u6b63\u5219\u5316), plus names of \
specific methods, models or quantities that belong to the aspect. Material from closely related techniques often \
answers the question (e.g. gradient computation described for OPC or SMO also applies to ILT): list such \
techniques in "related", and use the document list to see which ones the collection covers.

Reply with JSON only, "terms" as a separate array of at most 10 short strings (never inside the label):
{"aspects":[{"label":"short name","terms":["term 1","term 2"]}],"related":["..."]}"""


def _norm(q: str) -> str:
    return re.sub(r"\s+", " ", (q or "").strip()).lower()


def _dir(kb: KB):
    return kb.root / "compiled" / "queryplans"


def _doc_list(tree, limit: int = 3500) -> str:
    rows = []
    for nd in tree.nodes.values():
        if nd["kind"] == "doc":
            kw = ", ".join((nd.get("keywords") or [])[:6])
            rows.append(f"- {nd['title'][:60]}" + (f" ({kw})" if kw else ""))
    out = "\n".join(sorted(rows))
    return out[:limit]


def _salvage(label: str, terms) -> tuple[str, list[str]]:
    """Observed: the model sometimes writes the term list into the label ("name\\n[\"a\",\"b\"]" or
    "name/terms: a, b, c") instead of a "terms" array. Recover the terms rather than discard the aspect."""
    out = [str(t).strip() for t in (terms or []) if str(t).strip()] if isinstance(terms, list) else []
    if not out and label:
        head, _, rest = label.partition("\n")
        quoted = re.findall(r'"([^"\n]{1,40})"', rest or label)
        if quoted:
            out, label = quoted, head
        else:
            parts = [x.strip() for x in re.split(r"[,\uff0c\u3001;\n]", label) if x.strip()]
            if len(parts) >= 3:
                bits = re.split(r"[/:\uff1a]", parts[0])
                label, out = bits[0], [bits[-1].strip()] + parts[1:]
    return label.strip(), [t[:40] for t in dict.fromkeys(out)][:12]


def plan(kb: KB, comp, run: dict, cfg: dict, question: str, tree) -> dict:
    """The question's aspects; cached by (question, model, prompt version). Never raises: on any failure the plan
    is the question itself as a single aspect (navigation then behaves as before)."""
    from .ask import parse_response_obj
    key = hashlib.sha256(json.dumps([_norm(question), cfg.get("backend"), cfg.get("model"), PROMPT_VERSION],
                                    ensure_ascii=False).encode()).hexdigest()[:24]
    path = _dir(kb) / f"{key}.json"
    if path.exists():
        try:
            p = json.loads(path.read_text("utf-8"))
            return {**p, "cached": True}
        except (OSError, ValueError):
            pass
    fallback = {"aspects": [{"label": "question", "terms": [question]}], "related": [], "fallback": True}
    try:
        user = f"<question>{question}</question>\n\n# Documents in the collection\n{_doc_list(tree)}\n"
        res = comp.llm_step(run, cfg, SYSTEM, user, prefix="nav-plan-")
        d = parse_response_obj(res.text)
        aspects = []
        for a in (d.get("aspects") or [])[:5]:
            if not isinstance(a, dict):
                continue
            label, terms = _salvage(str(a.get("label") or ""), a.get("terms"))
            if terms:
                aspects.append({"label": (label or terms[0])[:40], "terms": terms})
        if not aspects:
            return fallback
        p = {"aspects": aspects, "related": [str(x)[:40] for x in (d.get("related") or [])][:6],
             "prompt": PROMPT_VERSION, "question": question}
        atomic_write(path, json.dumps(p, ensure_ascii=False, indent=1))
        return p
    except Exception as e:  # noqa: BLE001 — planning is an optimisation, never a point of failure
        return {**fallback, "error": str(e)[:200]}


def aspect_sections(kb: KB, tree, p: dict, per: int = 3) -> list[dict]:
    """For every aspect, its best sections (BM25 over title + summary + text with the aspect's terms)."""
    from .pageindex import section_index
    idx = section_index(kb)
    out = []
    for a in p.get("aspects", []):
        q = " ".join(a["terms"])
        keys = [k for _, k in idx.search(q, 4 * per) if k in tree.nodes][:per]
        out.append({"label": a["label"], "keys": keys})
    return out


__all__ = ["PROMPT_VERSION", "plan", "aspect_sections"]
