"""Binding a coding task to the knowledge base — derived, not hand-written.

A *task* is any program with tunable parameters and measured outputs (an ILT recipe, illumination settings, a
solver configuration). The only thing the task supplies is what every tunable program has anyway:

  TaskSpec   parameters (range, default, one-line doc), metrics (one-line doc), the objective as a function of the
             metrics, an evaluate(instance, params) -> metrics function, and training instances.

Everything that connects the task to knowledge is computed:

  1. grounding    each parameter / metric is related to a vocabulary symbol: "same", "increases", "decreases" or
                  none. Candidates come from lexical overlap with the registry (names, labels, aliases); a model
                  reads the docs and candidates twice, independently, and a grounding is kept only when both
                  readings agree (otherwise: abstain). Without a model only exact name/alias matches are used.
                  Items with no grounding get a task-local symbol automatically.
  2. text effects signed paths in the engine's fact base (stated effects, effects derived from laws, closure)
                  from a parameter's symbol to a metric's symbol; the sign is the product along the path, the sign
                  property of each predicate comes from the core vocabulary. Paths that disagree -> no sign.
  3. measured     probes on the training instances: central differences in normalised parameter space, sign
     effects      agreement across instances as confidence. Stored as effect objects with simulation evidence.
  4. objective    dS/dm by finite differences of the objective at the baseline metrics (no copied weights).
  5. table        dS/du_p = sum_m dS/dm * dm/du_p (measured magnitude; text sign with elasticity 1 otherwise).
  6. audit        a grounding whose text effects are contradicted by measurement is flagged — the binding is
                  checked against the program itself, not trusted.

The guided search and the blind baselines below work on any TaskSpec.
"""
from __future__ import annotations

import json
import math
import multiprocessing as mp
import re
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ..store import KB, now
from .registry import Registry

PROMPT_VERSION = "lkb-ground/2"
RELATIONS = ("same", "increases", "decreases", "none")
REL_SIGN = {"same": 1, "increases": 1, "decreases": -1}


# ---------------------------------------------------------------- the task
@dataclass
class TaskSpec:
    name: str
    description: str
    params: dict          # name -> {"low", "high", "default", "doc", optional "integer": bool, "log": bool}
    metrics: dict         # name -> {"doc"}
    objective: Callable   # metrics dict -> float (lower is better)
    evaluate: Callable    # (instance, params dict) -> metrics dict
    train: list
    scope: dict = field(default_factory=dict)

    def is_log(self, p):
        s = self.params[p]
        return s.get("log", s["low"] > 0 and s["high"] / s["low"] >= 20)

    def to_u(self, p, v):
        s = self.params[p]
        if self.is_log(p):
            return (math.log(v) - math.log(s["low"])) / (math.log(s["high"]) - math.log(s["low"]))
        return (v - s["low"]) / (s["high"] - s["low"])

    def from_u(self, p, u):
        s = self.params[p]
        u = min(1.0, max(0.0, u))
        v = (math.exp(math.log(s["low"]) + u * (math.log(s["high"]) - math.log(s["low"]))) if self.is_log(p)
             else s["low"] + u * (s["high"] - s["low"]))
        return int(round(v)) if s.get("integer") else float(v)

    def default(self):
        return {p: s["default"] for p, s in self.params.items()}

    def params_from_u(self, u):
        return {p: self.from_u(p, u[p]) for p in self.params}

    def u_from_params(self, x):
        return {p: self.to_u(p, x.get(p, s["default"])) for p, s in self.params.items()}


# ---------------------------------------------------------------- evaluation (parallel, any task)
_SPEC: TaskSpec | None = None


def _run_one(args):
    inst, params = args
    m = _SPEC.evaluate(inst, params)
    return {**m, "score": float(_SPEC.objective(m))}


class Evaluator:
    """Counts evaluations; workers > 0 uses a process pool (fork: the spec is inherited, not pickled)."""

    def __init__(self, spec: TaskSpec, workers: int = 0, on_progress=None):
        self.spec, self.workers, self.count, self.on_progress = spec, workers, 0, on_progress
        self._pool = None

    def many(self, jobs):
        global _SPEC
        _SPEC = self.spec
        if self.workers and len(jobs) > 1:
            if self._pool is None:
                self._pool = mp.get_context("fork").Pool(self.workers)
            out = self._pool.map(_run_one, jobs)
        else:
            out = [_run_one(j) for j in jobs]
        self.count += len(jobs)
        if self.on_progress:
            self.on_progress(self.count)
        return out

    def close(self):
        if self._pool is not None:
            self._pool.close()
            self._pool = None


# ---------------------------------------------------------------- 1. grounding
_TOK = re.compile(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])|\d+")
_STOP = {"the", "of", "a", "an", "in", "to", "and", "or", "for", "per", "by", "on", "is", "with", "at", "as", "nm",
         "value", "number", "term", "its", "this", "that", "be", "from", "how", "which", "when", "used"}


def _tokens(s: str) -> set:
    return {t.lower() for t in _TOK.findall(s.replace("_", " ")) if t.lower() not in _STOP and len(t) > 1}


def _sym_text(name, spec):
    return f"{name} {spec.get('label', '')} {' '.join(spec.get('aliases', []))}"


def candidates(reg: Registry, text: str, k: int = 10) -> list[str]:
    """Registry symbols ranked by IDF-weighted token overlap with the item's name and doc."""
    docs = {s: _tokens(_sym_text(s, v)) for s, v in reg.symbols.items()}
    df: dict = {}
    for toks in docs.values():
        for t in toks:
            df[t] = df.get(t, 0) + 1
    n = max(1, len(docs))
    q = _tokens(text)
    score = {s: sum(math.log(1 + n / df[t]) for t in q & toks) for s, toks in docs.items()}
    return [s for s, v in sorted(score.items(), key=lambda kv: (-kv[1], kv[0])) if v > 0][:k]


GROUND_SYSTEM = """[[LKB:GROUND]]
You connect the parameters and metrics of a program to the symbols of a knowledge base, so that what the knowledge
base knows about the symbols can be applied to the program. For each item decide its relation to ONE candidate
symbol:
  same       the item IS the quantity the symbol denotes (possibly in other units or as a statistic of it):
             every statement the knowledge base makes about the symbol must hold for the item, verbatim. If the
             item is a weight, penalty, setting or count ABOUT the quantity, or merely causes or tracks it, it is
             not "same" — use increases/decreases if that follows from the item's definition, otherwise none
  increases  raising the item raises the symbol's quantity, by the item's own definition (not by a guess about
             the physics)
  decreases  raising the item lowers the symbol's quantity, by definition
  none       no candidate fits; prefer none over a loose fit — a wrong link imports wrong knowledge
Reason briefly about each item first. Then end with one line per item, exactly:
GROUND: <item> -> <relation> <symbol>
(for none: GROUND: <item> -> none)"""


def _ground_prompt(spec: TaskSpec, reg: Registry, cands: dict, reverse: bool) -> str:
    lines = [f"# Program\n{spec.name}: {spec.description}\n", "# Items"]
    for role, items in (("parameter", spec.params), ("metric", spec.metrics)):
        for name, s in items.items():
            cs = cands[name][::-1] if reverse else cands[name]
            opts = "; ".join(f"{c} ({reg.symbols[c].get('kind')}: {reg.symbols[c].get('label', '')})" for c in cs) or "none"
            lines.append(f"- {name} [{role}]: {s.get('doc', '')}\n  candidates: {opts}")
    return "\n".join(lines)


def parse_ground(text: str, items: set, reg: Registry) -> dict:
    out = {}
    for m in re.finditer(r"^\s*GROUND:\s*([A-Za-z_][\w]*)\s*->\s*(same|increases|decreases|none)\b[ \t]*([^\s,;]*)", text, re.M):
        item, rel, sym = m.group(1), m.group(2), m.group(3).strip("`*.")
        if item not in items:
            continue
        if rel == "none" or not sym:
            out[item] = None
        else:
            sym = sym if sym in reg.symbols else reg.resolve(sym)
            out[item] = [rel, sym] if sym else None
    return out


def ground(kb: KB, spec: TaskSpec, comp=None, cfg: dict | None = None, readings: int = 2) -> dict:
    """{"grounding": {item: [relation, symbol] | None}, "readings": [...], "candidates": {...}, ...}"""
    reg = Registry.load(kb)
    items = {**spec.params, **spec.metrics}
    cands = {n: candidates(reg, f"{n} {s.get('doc', '')}") for n, s in items.items()}
    exact = {}
    for n in items:
        r = n if n in reg.symbols else reg.resolve(n)
        exact[n] = ["same", r] if r else None
    reads, run = [], None
    if comp is not None and cfg is not None and cfg.get("backend") not in (None, "none"):
        from ..compiler import new_run_id
        run = {"id": new_run_id(), "kind": "ground", "task": spec.name, "timeline": [], "started": now()}
        for i in range(readings):
            res = comp.llm_step(run, {**cfg, "json_mode": False}, GROUND_SYSTEM, _ground_prompt(spec, reg, cands, bool(i % 2)),
                                prefix=f"ground{i + 1}-")
            reads.append(parse_ground(res.text, set(items), reg))
        run.update(status="done", finished=now())
        comp._save_run(run)
    final, agreement = {}, {}
    for n in items:
        if not reads:
            final[n], agreement[n] = exact[n], "exact-name" if exact[n] else "none"
            continue
        vals = [r.get(n, "missing") for r in reads]
        if all(v == vals[0] for v in vals) and vals[0] != "missing":
            final[n], agreement[n] = vals[0], f"{len(vals)}/{len(vals)}"
        else:
            final[n], agreement[n] = None, "readings disagree: " + " vs ".join(str(v) for v in vals)
    for n, g in final.items():  # gate: a "same" link must agree in dimension with the item's declared unit
        unit = items[n].get("unit")
        if g and g[0] == "same" and unit is not None:
            try:
                du, ds = reg.unit(unit)[1], reg.dim_of(g[1])
                if not ds.any and not du.any and du != ds:
                    final[n], agreement[n] = None, f"gate: unit {unit} ({du}) vs {g[1]} ({ds})"
            except Exception as ex:  # noqa: BLE001 — an unknown unit cannot be checked; say so
                agreement[n] = str(agreement[n]) + f" (unit not checked: {ex})"
    return {"task": spec.name, "grounding": final, "agreement": agreement, "readings": reads, "candidates": cands,
            "run": run["id"] if run else None, "cost_usd": run.get("cost_usd") if run else None,
            "prompt_version": PROMPT_VERSION, "at": now()}


def save_binding(kb: KB, binding: dict) -> str:
    d = kb.root / "compute" / "tasks"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{binding['task']}.json"
    p.write_text(json.dumps(binding, ensure_ascii=False, indent=1), "utf-8")
    return p.name


def load_binding(kb: KB, task: str) -> dict | None:
    p = kb.root / "compute" / "tasks" / f"{task}.json"
    return json.loads(p.read_text("utf-8")) if p.exists() else None


# ---------------------------------------------------------------- 1b. vocabulary extension and targeted reading
def _kind_for(reg: Registry, unit: str | None) -> str:
    try:
        d = reg.unit(unit or "1")[1]
    except Exception:  # noqa: BLE001
        return "generic"
    pref = ["ratio", "length", "time", "energy", "intensity"]
    kinds = [k for k in pref if k in reg.data["kinds"]] + list(reg.data["kinds"])
    return next((k for k in kinds if not reg.kind_dim(k).any and reg.kind_dim(k) == d), "generic")


def local_symbol(spec: TaskSpec, item: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", f"{spec.name}_{item}")[:41]


def extend(kb: KB, spec: TaskSpec, binding: dict) -> list[str]:
    """Items with no grounding become task-local vocabulary symbols (label = the item's doc), validated like
    any vocabulary addition, so that the formaliser can state what the corpus says about them."""
    from .registry import add
    items = {**spec.params, **spec.metrics}
    added = []
    for n, g in binding["grounding"].items():
        if g:
            continue
        name = local_symbol(spec, n)
        reg = Registry.load(kb)
        if name not in reg.symbols:
            aliases = [a for a in {n.replace("_", " ")} if reg.resolve(a) is None]
            try:
                add(kb, "symbols", name, {"kind": _kind_for(reg, items[n].get("unit")), "label": items[n].get("doc", n),
                                          "aliases": aliases, "task": spec.name})
                added.append(name)
            except ValueError:
                continue
        binding["grounding"][n] = ["same", name]
        binding["agreement"][n] = "task-local symbol"
    binding.setdefault("local", []).extend(added)
    return added


def relevant_documents(kb: KB, spec: TaskSpec, items: list[str], per_item: int = 3, limit: int = 4,
                       comp=None, cfg: dict | None = None) -> list[str]:
    """Documents whose sections best match the items (section BM25 index). With a model, the query planner first
    turns the task into aspects with bilingual search terms (the corpus need not share the code's language)."""
    from .. import pageindex as PI
    bm = PI.section_index(kb)
    every = {**spec.params, **spec.metrics}
    queries = [f"{n.replace('_', ' ')} {every[n].get('doc', '')}" for n in items]
    if comp is not None and cfg is not None and cfg.get("backend") not in (None, "none"):
        from .. import queryplan as QP
        from ..compiler import new_run_id
        question = (f"How do the settings of this program affect its results? Program: {spec.description}. "
                    + "Settings: " + "; ".join(f"{p} ({every[p].get('doc', '')})" for p in spec.params) + ". Results: "
                    + "; ".join(f"{m} ({every[m].get('doc', '')})" for m in spec.metrics))
        run = {"id": new_run_id(), "kind": "task-plan", "task": spec.name, "timeline": []}
        tree = _DocList(kb)
        plan = QP.plan(kb, comp, run, cfg, question, tree)
        if not plan.get("fallback"):  # the planned, bilingual aspects replace the code-language item queries
            queries = [" ".join(a["terms"]) for a in plan.get("aspects", [])]
            per_item = max(per_item, 5)
    score: dict = {}
    for q in queries:
        for rank, (sc, key) in enumerate(bm.search(q, per_item)):
            p = bm.payload(key)["path"]
            score[p] = score.get(p, 0.0) + 1.0 / (1 + rank)
    return [p for p, _ in sorted(score.items(), key=lambda kv: -kv[1])][:limit]


class _DocList:
    """The minimal tree interface queryplan uses to list the collection's documents."""

    def __init__(self, kb: KB):
        from .. import sources as S
        paths = S.list_md_by_policy(kb, "compile")
        self.nodes = {p: {"kind": "doc", "title": t or p} for p, t in S.doc_titles(kb, paths).items()}


def read_for_task(kb: KB, spec: TaskSpec, binding: dict, comp, cfg: dict, actor: str, limit: int = 4) -> dict:
    """Formalise the documents most relevant to the task's items with the extended vocabulary."""
    from .formalize import Formalizer
    items = [n for n, g in binding["grounding"].items() if g]
    docs = relevant_documents(kb, spec, items, limit=limit, comp=comp, cfg=cfg)
    rep = Formalizer(kb, comp).run(actor, cfg, paths=docs, force=True) if docs else {"documents": 0}
    binding["read"] = {"documents": docs, "accepted": rep.get("accepted"), "cost_usd": rep.get("cost_usd"), "at": now()}
    return rep


def save_probe(kb: KB, task: str, pr: dict) -> None:
    """The probe record (per-instance derivatives and baselines) next to the binding: conditioned guidance needs
    the per-instance data, not only the averaged effect objects."""
    d = kb.root / "compute" / "tasks"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{task}.probe.json").write_text(json.dumps({**pr, "at": now()}, ensure_ascii=False), "utf-8")


def load_probe(kb: KB, task: str) -> dict | None:
    p = kb.root / "compute" / "tasks" / f"{task}.probe.json"
    return json.loads(p.read_text("utf-8")) if p.exists() else None


# ---------------------------------------------------------------- 2. text effects as signed paths
def usable_objects(kb: KB, measured: bool = False) -> list[dict]:
    """Corpus knowledge: approved objects, plus proposed ones that every independent reading confirmed (not
    ambiguous). Measured objects (source "measured") are excluded unless asked for: text effects must never be
    measurements in disguise (observed: a second run read the first run's probes back as "text")."""
    from . import objects as O
    return [o for o in O.load_all(kb, ("approved", "proposed"))
            if (measured or o.get("source") != "measured")
            and (o.get("status") == "approved" or (o.get("confirmed", True) and not o.get("ambiguous")))]


def signed_edges(kb: KB, objects: list[dict] | None = None) -> dict:
    """(a, b) -> [(sign, fact id)] for every true fact whose predicate has a sign in the vocabulary."""
    from .engine import Engine
    e = Engine(kb, objects=usable_objects(kb) if objects is None else objects)
    fb = e.factbase()
    preds = e.reg.data.get("predicates", {})
    out: dict = {}
    for f in fb.facts:
        sg = (preds.get(f.pred) or {}).get("sign")
        if not f.truth or not sg or len(f.args) != 2:
            continue
        out.setdefault((f.args[0], f.args[1]), []).append((int(sg), f.id))
    return out


def text_effects(kb: KB, spec: TaskSpec, grounding: dict, depth: int = 3, edges: dict | None = None) -> list[dict]:
    edges = signed_edges(kb) if edges is None else edges
    nxt: dict = {}
    for (a, b), lst in edges.items():
        for sg, fid in lst:
            nxt.setdefault(a, []).append((b, sg, fid))

    def paths(src):  # all simple paths up to `depth` edges: {node: [(sign, [fact ids])]}
        out, stack = {src: [(1, [])]}, [(src, 1, [], {src})]
        while stack:
            x, s, fids, seen = stack.pop()
            if len(fids) >= depth:
                continue
            for y, sg, fid in nxt.get(x, []):
                if y in seen:
                    continue
                out.setdefault(y, []).append((s * sg, fids + [fid]))
                stack.append((y, s * sg, fids + [fid], seen | {y}))
        return out
    res = []
    for p in spec.params:
        gp = grounding.get(p)
        if not gp:
            continue
        reach = paths(gp[1])
        for m in spec.metrics:
            gm = grounding.get(m)
            if not gm:
                continue
            found = [(REL_SIGN[gp[0]] * s * REL_SIGN[gm[0]], f) for s, f in reach.get(gm[1], []) if f]
            if not found:
                continue
            signs = {s for s, _ in found}
            res.append({"param": p, "metric": m, "sign": signs.pop() if len(signs) == 1 else None,
                        "conflict": len({s for s, _ in found}) > 1, "via": [gp, gm],
                        "paths": [f for _, f in sorted(found, key=lambda t: len(t[1]))][:3]})
    return res


# ---------------------------------------------------------------- 3. measured effects
def probe(ev: Evaluator, spec: TaskSpec, base: dict | None = None, du: float = 0.12, instances=None) -> dict:
    """{"effects": {param: {metric: {"grad", "agree", "per_instance"}}}, "baseline": {metric: mean}, ...}"""
    inst = instances or spec.train
    u0 = spec.u_from_params(base or spec.default())
    jobs, plan = [], []
    for i in inst:
        jobs.append((i, spec.params_from_u(u0)))
        plan.append((i, None, 0))
    for p in spec.params:
        for sg in (1, -1):
            if (sg > 0 and 1 - u0[p] >= du) or (sg < 0 and u0[p] >= du):
                for i in inst:
                    u = dict(u0)
                    u[p] = u0[p] + sg * du
                    jobs.append((i, spec.params_from_u(u)))
                    plan.append((i, p, sg))
    res = ev.many(jobs)
    base_r = {str(i): r for (i, p, s), r in zip(plan, res) if p is None}
    eff = {}
    for p in spec.params:
        eff[p] = {}
        for m in list(spec.metrics) + ["score"]:
            per = []
            for i in inst:
                plus = next((r for (j, pp, s), r in zip(plan, res) if pp == p and j == i and s > 0), None)
                minus = next((r for (j, pp, s), r in zip(plan, res) if pp == p and j == i and s < 0), None)
                b = base_r[str(i)]
                if plus and minus:
                    per.append((plus[m] - minus[m]) / (2 * du))
                elif plus:
                    per.append((plus[m] - b[m]) / du)
                elif minus:
                    per.append((b[m] - minus[m]) / du)
            if per:
                g = float(np.mean(per))
                nz = [x for x in per if abs(x) > 1e-12]
                agree = (max(sum(x > 0 for x in nz), sum(x < 0 for x in nz)) / len(per)) if nz else 0.0
                eff[p][m] = {"grad": g, "agree": agree, "per_instance": [float(x) for x in per]}
    baseline = {m: float(np.mean([base_r[str(i)][m] for i in inst])) for m in spec.metrics}
    per_base = {str(i): {m: float(base_r[str(i)][m]) for m in spec.metrics} for i in inst}
    return {"effects": eff, "baseline": baseline, "instance_baselines": per_base, "du": du, "instances": [str(i) for i in inst], "evaluations": len(jobs)}


def measured_objects(spec: TaskSpec, grounding: dict, pr: dict, simulator: dict, min_agree: float = 0.67) -> list[dict]:
    """Effect objects for the store; items without a grounding use task-local symbols '<task>.<item>'."""
    sym = lambda x: (grounding.get(x) or [None, None])[1] if (grounding.get(x) or [None])[0] == "same" else f"{spec.name}.{x}"  # noqa: E731
    out = []
    for p, ms in pr["effects"].items():
        for m, v in ms.items():
            if m == "score" or v["agree"] < min_agree or not v["grad"]:
                continue
            out.append({"kind": "effect", "predicate": "increases" if v["grad"] > 0 else "decreases",
                        "args": [sym(p), sym(m)], "source": "measured", "task": spec.name, "task_args": [p, m],
                        "scope": dict(spec.scope), "elasticity_u": v["grad"],
                        "evidence": [{"kind": "simulation", "probe": {
                            "simulator": simulator, "layouts": pr["instances"], "parameter": p, "metric": m,
                            "du": pr["du"], "grad": v["grad"], "agree": v["agree"], "per_layout": v["per_instance"]}}]})
    return out


def measured_from_store(objs: list[dict], spec: TaskSpec) -> dict:
    """The probe-shaped effects of a task back from stored measured objects (status not rejected)."""
    eff: dict = {}
    for o in objs:
        if o.get("source") != "measured" or o.get("task") != spec.name or o.get("status") == "rejected":
            continue
        p, m = (o.get("task_args") or [None, None])
        pr = (o.get("evidence") or [{}])[0].get("probe") or {}
        if p in spec.params and m in spec.metrics:
            eff.setdefault(p, {})[m] = {"grad": float(o.get("elasticity_u", pr.get("grad", 0.0))),
                                        "agree": float(pr.get("agree", 1.0)), "id": o.get("id")}
    return eff


# ---------------------------------------------------------------- 4-5. objective derivative and knowledge table
def objective_grad(spec: TaskSpec, m0: dict) -> dict:
    out = {}
    for m in spec.metrics:
        h = 1e-3 * max(1.0, abs(m0[m]))
        up, dn = dict(m0), dict(m0)
        up[m] += h
        dn[m] -= h
        out[m] = (spec.objective(up) - spec.objective(dn)) / (2 * h)
    return out


def knowledge_table(spec: TaskSpec, baseline: dict, measured: dict | None, text: list[dict] | None,
                    min_agree: float = 0.67) -> dict:
    """{param: {"dS": float | None, "sources": [...], "terms": {metric: (dm/du, source)}}}"""
    dSdm = objective_grad(spec, baseline)
    table = {p: {"dS": None, "sources": [], "terms": {}} for p in spec.params}
    for p, ms in (measured or {}).items():
        for m, v in ms.items():
            if m in spec.metrics and v["agree"] >= min_agree:
                table[p]["terms"][m] = (v["grad"], "simulation")
    for t in text or []:
        if t["sign"] is None or t["metric"] in table[t["param"]]["terms"]:
            continue
        table[t["param"]]["terms"][t["metric"]] = (t["sign"] * max(abs(baseline[t["metric"]]), 1e-6), "text")
    for p, row in table.items():
        if row["terms"]:
            row["dS"] = float(sum(dSdm[m] * g for m, (g, _) in row["terms"].items()))
            row["sources"] = sorted({s for _, s in row["terms"].values()})
    return {"table": table, "dSdm": dSdm}


def conditioned_effects(spec: TaskSpec, pr: dict, m0: dict) -> tuple[dict, dict]:
    """Effects for one new instance, from the training instances weighted by similarity of their metrics at the
    default settings to the new instance's (m0: one evaluation every strategy spends anyway). No features are
    designed: the program's own outputs describe the instance. Returns (effects, weights)."""
    base = pr["instance_baselines"]
    names = list(base)
    scale = {m: max(1e-9, float(np.mean([abs(base[i][m]) for i in names]))) for m in spec.metrics}
    dist = {i: math.sqrt(sum(((base[i][m] - m0[m]) / scale[m]) ** 2 for m in spec.metrics)) for i in names}
    h = max(1e-6, float(np.median(list(dist.values()))))
    w = {i: math.exp(-0.5 * (dist[i] / h) ** 2) for i in names}
    tot = sum(w.values())
    eff = {}
    for p, ms in pr["effects"].items():
        eff[p] = {}
        for m, v in ms.items():
            if m == "score":
                continue
            per = dict(zip(pr["instances"], v["per_instance"]))
            g = sum(w[i] * per[i] for i in names) / tot
            agree = abs(sum(w[i] * np.sign(per[i]) for i in names)) / tot
            eff[p][m] = {"grad": float(g), "agree": float(agree)}
    return eff, {i: round(w[i] / tot, 3) for i in names}


def s_guided_conditioned(ev, spec, inst, budget, pr, text=None, min_agree=0.67):
    """Evaluate the default, derive the instance-conditioned table from that result, then search as s_guided
    (the default evaluation is counted in the budget)."""
    r0 = ev.many([(inst, spec.default())])[0]
    eff, weights = conditioned_effects(spec, pr, r0)
    table = knowledge_table(spec, {m: r0[m] for m in spec.metrics}, eff, text, min_agree)["table"]
    info = {"weights": weights, "table": {p: {"dS": v["dS"], "sources": v["sources"]} for p, v in table.items()}}
    if not any(v["dS"] for v in table.values()):
        return {"best": r0["score"], "params": spec.default(), "trace": [r0["score"]], **info}
    res = s_guided(ev, spec, inst, budget - 1, table, skip_default=True, default_score=r0["score"])
    best = min(r0["score"], res["best"])
    return {"best": best, "params": res["params"] if res["best"] <= r0["score"] else spec.default(),
            "trace": [r0["score"]] + [min(r0["score"], x) for x in res["trace"]], **info}


def audit(text: list[dict], measured: dict, min_agree: float = 0.67) -> dict:
    """Text effects vs measurement on the same (param, metric): a contradiction implicates the grounding or the
    source — it is reported with the path, so a reviewer sees which link to cut."""
    agree, contradict, untested = [], [], []
    for t in text:
        if t["sign"] is None:
            continue
        v = (measured.get(t["param"]) or {}).get(t["metric"])
        if not v or v["agree"] < min_agree:
            untested.append(t)
        elif (v["grad"] > 0) == (t["sign"] > 0):
            agree.append(t)
        else:
            contradict.append(t)
    return {"agree": agree, "contradict": contradict, "untested": untested}


# ---------------------------------------------------------------- search strategies (any task)
def s_default(ev, spec, inst, budget):
    r = ev.many([(inst, spec.default())])[0]
    return {"best": r["score"], "params": spec.default(), "trace": [r["score"]]}


def s_random(ev, spec, inst, budget, seed=0):
    rng = np.random.default_rng(seed)
    cands = [spec.params_from_u({p: float(rng.random()) for p in spec.params}) for _ in range(budget)]
    sc = [r["score"] for r in ev.many([(inst, c) for c in cands])]
    i = int(np.argmin(sc))
    return {"best": sc[i], "params": cands[i], "trace": list(np.minimum.accumulate(sc))}


def s_coordinate(ev, spec, inst, budget, delta=0.25):
    u = spec.u_from_params(spec.default())
    best = ev.many([(inst, spec.params_from_u(u))])[0]["score"]
    trace, used = [best], 1
    for p in list(spec.params) * 3:
        for sg in (1, -1):
            if used >= budget:
                return {"best": best, "params": spec.params_from_u(u), "trace": trace}
            c = dict(u)
            c[p] = min(1.0, max(0.0, u[p] + sg * delta))
            if c[p] == u[p]:
                continue
            s = ev.many([(inst, spec.params_from_u(c))])[0]["score"]
            used += 1
            if s < best:
                best, u = s, c
                trace.append(best)
                break
            trace.append(best)
    return {"best": best, "params": spec.params_from_u(u), "trace": trace}


def s_guided(ev, spec, inst, budget, table, alphas=(0.15, 0.3, 0.5, 0.8), skip_default=False,
             default_score=None):
    """Line search along -dS/du over parameters with known effects, then refine the strongest ones only in their
    beneficial direction."""
    u0 = spec.u_from_params(spec.default())
    known = {p: v["dS"] for p, v in table.items() if v["dS"] not in (None, 0.0)}
    if not known:
        return s_default(ev, spec, inst, budget)
    scale = max(abs(x) for x in known.values())
    d = {p: -known.get(p, 0.0) / scale for p in spec.params}
    pts = ([] if skip_default else [dict(u0)]) + [{p: min(1.0, max(0.0, u0[p] + a * d[p])) for p in spec.params}
                                                  for a in alphas]
    pts = pts[:max(1, min(len(pts), budget))]
    sc = [r["score"] for r in ev.many([(inst, spec.params_from_u(x)) for x in pts])]
    i = int(np.argmin(sc))
    best, u, trace, used = sc[i], pts[i], list(np.minimum.accumulate(sc)), len(pts)
    if default_score is not None and default_score <= best:  # the line search found nothing better than the start
        best, u = default_score, dict(u0)
    strongest = sorted(known, key=lambda p: -abs(known[p]))
    step, k = 0.15, 0
    while used < budget and strongest:
        p = strongest[k % len(strongest)]
        k += 1
        c = dict(u)
        c[p] = min(1.0, max(0.0, u[p] - math.copysign(step, known[p])))
        if c[p] == u[p]:
            if k > 3 * len(strongest):
                break
            continue
        s = ev.many([(inst, spec.params_from_u(c))])[0]["score"]
        used += 1
        if s < best:
            best, u = s, c
        trace.append(best)
        if k % len(strongest) == 0:
            step *= 0.6
    return {"best": best, "params": spec.params_from_u(u), "trace": trace}


__all__ = ["TaskSpec", "Evaluator", "candidates", "ground", "extend", "relevant_documents", "read_for_task",
           "usable_objects", "local_symbol", "save_probe", "load_probe", "save_binding", "load_binding", "signed_edges",
           "text_effects", "probe", "measured_objects", "measured_from_store", "objective_grad", "knowledge_table",
           "audit", "conditioned_effects", "s_guided_conditioned", "s_default", "s_random", "s_coordinate", "s_guided"]
