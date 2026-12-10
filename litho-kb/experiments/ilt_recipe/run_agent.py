"""LLM recipe agent on unseen TEST layouts: without vs with the knowledge system's knowledge pack. Equal budget."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from lithokb.ask import parse_response_obj  # noqa: E402
from lithokb.cards import Cards  # noqa: E402
from lithokb.compiler import Compiler, new_run_id  # noqa: E402
from lithokb.kc import objects as O  # noqa: E402
from lithokb.lab import ilt  # noqa: E402
from lithokb.lab import patterns as P  # noqa: E402
from lithokb.lab import recipe as RC  # noqa: E402
from lithokb.store import KB  # noqa: E402

SCR = os.environ.get("LKB_LAB_DIR", "lab-out/")
ROUNDS = 5
DESC = {"semi_dense_lines_192": "lines 64 nm wide at 192 nm pitch", "isolated_line": "one isolated 64 nm line",
        "comb": "a comb: one horizontal bar with vertical teeth", "mixed": "a long line, a row of 80 nm contacts, a short line",
        "staggered_contacts": "staggered 72 nm contacts", "line_ends_gap64": "line ends facing each other with a 64 nm gap"}

SYSTEM = """[[LKB:RECIPE-AGENT]] You tune the recipe of a pixel-based ILT (inverse lithography) optimiser for one layout.
Each recipe you propose is run in a lithography simulator and scored; LOWER score is better:
score = mean|EPE| + 0.5 * p95|EPE| + 0.5 * PV band + 2 * (mask rule violations / 100) + 2 * max(0, complexity - 1.5)
(EPE and PV band in nm; complexity = mask perimeter / target perimeter).
Recipe parameters (name: default, allowed range):
  step: 1.0, 0.05-8 (normalised gradient step)      momentum: 0.0, 0-0.95
  iterations: 40, 5-200                              beta: 4, 1-12 (mask sigmoid steepness)
  resist_a: 30, 5-120 (resist steepness in the loss) tv: 0, 0-0.5 (total-variation regulariser weight)
  bin: 0, 0-1 (binarisation penalty weight)          pw: 0, 0-1 (process-window weight)
  pw_defocus: 40, 10-80 (nm, defocus of the corners used when pw > 0)
You have a limited number of runs; use each one to improve the best score so far.
Reply with JSON only: {"reasoning": "...", "recipe": {"step": ..., ...}}"""


def knowledge_pack(kb_path, probe, tables):
    objs = O.load_all(KB(kb_path))
    meas = [o for o in objs if o.get("source") == "measured"]
    lines = ["## Measured effects (simulation probes on 6 OTHER layouts; derivative per unit of the parameter's range, "
             "sign agreement across layouts)"]
    inv = {"ilt_tv": "tv", "ilt_bin": "bin", "ilt_pw": "pw", "ilt_iterations": "iterations", "learning_rate": "step",
           "momentum_term": "momentum"}
    for o in meas:
        pr = o["evidence"][0]["probe"]
        lines.append(f"- raising {inv.get(o['args'][0], o['args'][0])} {o['predicate']} {o['args'][1]} "
                     f"(d/du = {pr['grad']:+.2f}, agreement {pr['agree']:.2f})")
    lines.append("## Stated in the course documents (verified quotes)")
    for o in objs:
        if o["kind"] == "effect" and o.get("source") != "measured" and set(o["args"]) & {"reg_weight", "ilt_tv", "m_complexity", "m_mrc", "ilt_iterations", "learning_rate", "momentum_term"}:
            e = (o.get("evidence") or [{}])[0]
            lines.append(f"- {o['predicate']}({', '.join(o['args'])}) — {e.get('path')}: \"{(e.get('quote') or '')[:70]}\"")
    for o in objs:
        if o["kind"] == "value" and o.get("symbol") == "ilt_iterations":
            lines.append(f"- typical iterations {o['value']:g} (\"{(o['evidence'][0].get('quote') or '')[:50]}\")")
    lines.append("## Computed from these effects (chain rule over the score): d score / d u per parameter "
                 "(negative = raising it lowers the score)")
    lines.append(", ".join(f"{p}: {v:+.1f}" for p, v in tables["guided_both"].items() if v is not None))
    return "\n".join(lines)


def run(kb_path, layouts, with_kb):
    kb = KB(kb_path)
    comp = Compiler(kb, Cards(kb))
    cfg = {**kb.config["llm"]}
    bench = json.load(open(SCR + "lab/bench_B6.json"))
    probe = json.load(open(SCR + "lab/probe.json"))
    pack = knowledge_pack(kb_path, probe, bench["tables"]) if with_kb else ""
    ev = RC.Evaluator(2)
    out = {}
    for lay in layouts:
        run_ = {"id": new_run_id(), "kind": "recipe-agent", "by": "lab", "timeline": [], "layout": lay, "with_kb": with_kb}
        hist = []
        r0 = ev.many([(lay, dict(ilt.DEFAULT))])[0]
        hist.append((dict(ilt.DEFAULT), r0))
        for k in range(ROUNDS):
            h = "\n".join(f"run {i}: {json.dumps({p: round(v, 3) if isinstance(v, float) else v for p, v in rc.items()})} -> "
                          f"score {res['score']:.2f} (EPE mean {res['epe_mean']:.2f}, p95 {res['epe_p95']:.2f}, PVB {res['pvb']:.2f}, "
                          f"MRC {res['mrc']}, complexity {res['complexity']:.2f})" for i, (rc, res) in enumerate(hist))
            user = (f"Layout: {DESC[lay]}.\n\n" + (f"# Knowledge from the knowledge system\n{pack}\n\n" if with_kb else "")
                    + f"# Runs so far\n{h}\n\nPropose run {len(hist)} of {ROUNDS + 1}.")
            try:
                res = comp.llm_step(run_, cfg, SYSTEM, user, prefix=f"r{k}-")
                rec = ilt.clip_recipe(parse_response_obj(res.text).get("recipe") or {})
            except Exception as e:  # noqa: BLE001
                rec = dict(hist[-1][0])
                run_.setdefault("errors", []).append(str(e)[:200])
            hist.append((rec, ev.many([(lay, rec)])[0]))
        comp._save_run({**run_, "status": "done", "history": [(rc, res["score"]) for rc, res in hist]})
        best = min(res["score"] for _, res in hist)
        out[lay] = {"best": best, "default": r0["score"], "trace": [res["score"] for _, res in hist],
                    "cost": sum(c.get("cost_usd", 0) or 0 for c in run_.get("calls", []))}
        print(("KB   " if with_kb else "noKB ") + lay, round(best, 2), [round(x, 2) for x in out[lay]["trace"]], flush=True)
    ev.close()
    return out


if __name__ == "__main__":
    t = time.time()
    lays = P.TEST
    res = {"no_kb": run(SCR + "kb_recipe", lays, False), "with_kb": run(SCR + "kb_recipe", lays, True)}
    json.dump(res, open(SCR + "lab/agent.json", "w"), indent=1)
    for cond, rows in res.items():
        import numpy as np
        print(cond, "mean best", round(float(np.mean([v["best"] for v in rows.values()])), 2),
              "cost", round(sum(v["cost"] for v in rows.values()), 4))
    print("seconds", round(time.time() - t))
