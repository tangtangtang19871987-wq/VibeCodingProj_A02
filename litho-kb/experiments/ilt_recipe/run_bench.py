"""Recipe benchmark on unseen TEST layouts at an equal budget of simulator evaluations per layout."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import numpy as np  # noqa: E402

from lithokb.kc import objects as O  # noqa: E402
from lithokb.lab import ilt  # noqa: E402
from lithokb.lab import patterns as P  # noqa: E402
from lithokb.lab import recipe as RC  # noqa: E402
from lithokb.store import KB  # noqa: E402

SCR = os.environ.get("LKB_LAB_DIR", "lab-out/")
BUDGET = int(sys.argv[1]) if len(sys.argv) > 1 else 6

# binding: recipe parameters and metrics of the ILT code <-> symbols of the knowledge system
PARAM_SYMS = {"tv": {"ilt_tv", "reg_weight"}, "step": {"learning_rate", "ilt_step"}, "momentum": {"momentum_term"},
              "iterations": {"ilt_iterations"}, "bin": {"ilt_bin"}, "pw": {"ilt_pw"}}
METRIC_SYMS = {"epe_mean": {"EPE", "max_EPE"}, "epe_p95": {"EPE", "max_EPE"}, "pvb": {"m_pvb"}, "mrc": {"m_mrc"},
               "complexity": {"m_complexity"}}


def text_effects(kb_path):
    """Recipe effects from the formalised corpus, with one-step sign composition through metric symbols and
    trade-offs (conflicts_with) — computed, not hand-written."""
    # corpus knowledge only: measured (simulation) objects live in the same store and must not leak in here
    objs = [o for o in O.load_all(KB(kb_path)) if o["kind"] == "effect" and o.get("status") != "rejected"
            and o.get("source") != "measured"]
    sign = {"increases": 1, "decreases": -1}
    direct = {}  # (symbol a, symbol b) -> sign
    conflicts = set()
    for o in objs:
        a, b = o["args"][0], o["args"][1]
        if o["predicate"] in sign and not o.get("negated"):
            direct[(a, b)] = sign[o["predicate"]]
        if o["predicate"] == "conflicts_with":
            conflicts.add((a, b))
            conflicts.add((b, a))
    out, why = [], []
    for p, psyms in PARAM_SYMS.items():
        for m, msyms in METRIC_SYMS.items():
            s, how = None, None
            for ps in psyms:
                for ms in msyms:
                    if (ps, ms) in direct:
                        s, how = direct[(ps, ms)], f"{ps}->{ms}"
                    else:  # one intermediate symbol: p -> x -> m (sign product)
                        for (x1, x2), s1 in direct.items():
                            if x1 == ps and (x2, ms) in direct:
                                s, how = s1 * direct[(x2, ms)], f"{ps}->{x2}->{ms}"
                    if s is None:  # trade-off: p improves x, and x conflicts with m
                        for (x1, x2), s1 in direct.items():
                            if x1 == ps and (x2, ms) in conflicts and s1 < 0:
                                s, how = 1, f"{ps}->{x2} conflicts {ms}"
            if s is not None:
                out.append({"param": p, "metric": m, "sign": s})
                why.append(f"{p} -> {m}: {'+' if s > 0 else '-'} ({how})")
    return out, why


if __name__ == "__main__":
    t0 = time.time()
    probe = json.load(open(SCR + "lab/probe.json"))
    tfx, why = text_effects(SCR + "kb_recipe")
    tables = {"guided_text": RC.knowledge_table(None, tfx), "guided_sim": RC.knowledge_table(probe, None),
              "guided_both": RC.knowledge_table(probe, tfx)}
    ev = RC.Evaluator(4)
    SET = sys.argv[2] if len(sys.argv) > 2 else "TEST"
    import os
    if os.path.exists(SCR + "lab/bench_B6.json") and SET != "TEST":
        prev = json.load(open(SCR + "lab/bench_B6.json"))   # the same transfer recipe (found once on TRAIN)
        transfer, train_cost = prev["transfer_recipe"], prev["knowledge_cost_evals"]["transfer_search"]
    else:
        # 'transfer': the best recipe a random search finds on the TRAIN layouts (24 candidates x 6 layouts)
        rng = np.random.default_rng(123)
        cands = [RC.recipe_from_u({p: float(rng.random()) for p in RC.PARAMS}) for _ in range(24)] + [dict(ilt.DEFAULT)]
        res = ev.many([(lay, c) for c in cands for lay in P.TRAIN])
        sc = np.array([r["score"] for r in res]).reshape(len(cands), len(P.TRAIN)).mean(1)
        transfer = cands[int(np.argmin(sc))]
        train_cost = ev.count
    rows = {}
    for lay in getattr(P, SET):
        r = {"default": RC.s_default(ev, lay, BUDGET)["best"],
             "coordinate": RC.s_coordinate(ev, lay, BUDGET)["best"],
             "random": float(np.mean([RC.s_random(ev, lay, BUDGET, seed=s)["best"] for s in range(3)])),
             "transfer": RC.s_transfer(ev, lay, BUDGET, transfer)["best"]}
        for name, tab in tables.items():
            r[name] = RC.s_guided(ev, lay, BUDGET, tab)["best"]
        r["guided_both_from_transfer"] = RC.s_guided(ev, lay, BUDGET, tables["guided_both"], start=transfer)["best"]
        rows[lay] = r
        print(lay, {k: round(v, 2) for k, v in r.items()}, flush=True)
    ev.close()
    strategies = list(next(iter(rows.values())).keys())
    summary = {s: {"mean_score": float(np.mean([rows[l][s] for l in rows])),
                   "vs_default": float(np.mean([(rows[l]["default"] - rows[l][s]) / rows[l]["default"] for l in rows])),
                   "wins_vs_coordinate": int(sum(rows[l][s] < rows[l]["coordinate"] for l in rows)),
                   "wins_vs_random": int(sum(rows[l][s] < rows[l]["random"] for l in rows))} for s in strategies}
    out = {"budget": BUDGET, "rows": rows, "summary": summary, "text_effects": why, "transfer_recipe": transfer,
           "knowledge_cost_evals": {"probe": probe["evaluations"], "transfer_search": train_cost},
           "tables": {k: {p: v["dS"] for p, v in t.items()} for k, t in tables.items()}, "seconds": time.time() - t0}
    json.dump(out, open(SCR + f"lab/bench_B{BUDGET}{'' if SET == 'TEST' else '_' + SET}.json", "w"), indent=1)
    print("TEXT EFFECTS", why)
    for s, v in summary.items():
        print(f"{s:26} mean {v['mean_score']:.2f}  improvement vs default {100 * v['vs_default']:.1f}%  "
              f"wins vs coordinate {v['wins_vs_coordinate']}/6  vs random {v['wins_vs_random']}/6")
    print("seconds", round(time.time() - t0))
