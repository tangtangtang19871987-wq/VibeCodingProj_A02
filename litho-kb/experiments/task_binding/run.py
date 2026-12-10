"""End-to-end, task-agnostic: bind a program to the knowledge base, acquire knowledge, tune on unseen instances.

For every task in lithokb.lab.tasks the same code runs, with no per-task mapping:
  1. binding     load the grounding written by kc.task.ground/extend (or ground now, offline: exact names only)
  2. text        signed paths in the knowledge base from parameter symbols to metric symbols
  3. measure     probes on the training instances -> measured effect objects (validated, stored)
  4. table       dS/du from the objective's derivative and the effects
  5. audit       text vs measurement
  6. benchmark   default / random / coordinate / guided at an equal budget on unseen instances; paired statistics

usage: LKB_KB=<kb dir> python experiments/task_binding/run.py [task ...] [--budget 6] [--workers 4] [--out dir]
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import numpy as np  # noqa: E402

from lithokb.kc import objects as O  # noqa: E402
from lithokb.kc import task as T  # noqa: E402
from lithokb.lab import patterns as P  # noqa: E402
from lithokb.lab import tasks as TK  # noqa: E402
from lithokb.lab.sim import Optics  # noqa: E402
from lithokb.store import KB  # noqa: E402


def wilcoxon_p(a, b):
    """Two-sided exact sign-rank p-value for paired samples (small n, no scipy)."""
    d = [x - y for x, y in zip(a, b) if abs(x - y) > 1e-12]
    n = len(d)
    if n == 0:
        return 1.0
    ranks = np.argsort(np.argsort(np.abs(d))) + 1
    w = sum(r for r, x in zip(ranks, d) if x > 0)
    import itertools
    tot = cnt = 0
    for signs in itertools.product((0, 1), repeat=n):
        s = sum(r for r, sg in zip(range(1, n + 1), signs) if sg)
        tot += 1
        cnt += abs(s - n * (n + 1) / 4) >= abs(w - n * (n + 1) / 4) - 1e-9
    return cnt / tot


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="*", default=list(TK.TASKS))
    ap.add_argument("--budget", type=int, default=6)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=os.environ.get("LKB_LAB_DIR", "lab-out"))
    ap.add_argument("--set", choices=["seen", "fresh"], default="seen",
                    help="seen: the 12 hand-made test layouts; fresh: 12 procedurally generated held-out clips")
    a = ap.parse_args()
    kb = KB(os.environ["LKB_KB"])
    test = list(P.TEST3) if a.set == "fresh" else list(P.TEST) + list(P.TEST2)
    os.makedirs(a.out, exist_ok=True)
    for name in a.tasks:
        spec = TK.TASKS[name]()
        t0 = time.time()
        b = T.load_binding(kb, name) or T.ground(kb, spec)
        g = b["grounding"]
        text = T.text_effects(kb, spec, g)
        ev = T.Evaluator(spec, workers=a.workers)
        pr = T.probe(ev, spec)
        T.save_probe(kb, name, pr)
        objs = T.measured_objects(spec, g, pr, {**Optics().__dict__, **TK.FAST})
        stored, rejected = [], []
        for o in objs:
            r = O.admit(kb, o, "lab", source="measured")
            (stored if r["ok"] else rejected).append(r["object"]["id"] if r["ok"] else r["errors"])
        measured = {p: {m: v for m, v in ms.items() if m != "score"} for p, ms in pr["effects"].items()}
        kt = T.knowledge_table(spec, pr["baseline"], measured, text)
        kt_text = T.knowledge_table(spec, pr["baseline"], None, text)
        au = T.audit(text, measured)
        rows = {}
        for inst in test:
            r = {"default": T.s_default(ev, spec, inst, 1)["best"],
                 "random": float(np.mean([T.s_random(ev, spec, inst, a.budget, seed=s)["best"] for s in range(3)])),
                 "coordinate": T.s_coordinate(ev, spec, inst, a.budget)["best"],
                 "guided": T.s_guided(ev, spec, inst, a.budget, kt["table"])["best"],
                 "guided_conditioned": T.s_guided_conditioned(ev, spec, inst, a.budget, pr, text)["best"]}
            if any(v["dS"] for v in kt_text["table"].values()):
                r["guided_text"] = T.s_guided(ev, spec, inst, a.budget, kt_text["table"])["best"]
            rows[inst] = r
            print(name, inst, {k: round(v, 2) for k, v in r.items()}, flush=True)
        ev.close()
        strategies = list(next(iter(rows.values())))
        summ = {}
        for s in strategies:
            sc = [rows[i][s] for i in test]
            summ[s] = {"mean": float(np.mean(sc)),
                       "vs_default": float(np.mean([(rows[i]["default"] - rows[i][s]) / rows[i]["default"] for i in test]))}
            for base in ("random", "coordinate"):
                if s != base:
                    bs = [rows[i][base] for i in test]
                    summ[s][f"wins_vs_{base}"] = sum(x < y - 1e-9 for x, y in zip(sc, bs))
                    summ[s][f"p_vs_{base}"] = wilcoxon_p(sc, bs)
        out = {"task": name, "set": a.set, "instances": test, "budget": a.budget, "grounding": g, "agreement": b.get("agreement"),
               "text_effects": text, "probe_evaluations": pr["evaluations"], "measured_stored": len(stored),
               "measured_rejected": rejected[:5], "table": {p: {"dS": v["dS"], "sources": v["sources"]}
                                                            for p, v in kt["table"].items()},
               "dSdm": kt["dSdm"], "audit": {k: [f"{t['param']}->{t['metric']} {t['sign']:+d}" for t in v]
                                              for k, v in au.items()},
               "rows": rows, "summary": summ, "seconds": time.time() - t0}
        with open(os.path.join(a.out, f"results_{name}_{a.set}.json"), "w") as f:
            json.dump(out, f, indent=1)
        print(json.dumps(summ, indent=1), flush=True)


if __name__ == "__main__":
    main()
