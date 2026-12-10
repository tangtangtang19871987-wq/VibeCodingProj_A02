import os
import sys, json, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from lithokb.lab import recipe as RC
OUT = os.environ.get("LKB_LAB_DIR", "lab-out/") + "lab/"
if __name__ == "__main__":
    ev = RC.Evaluator(4)
    t = time.time()
    pr = RC.probe(ev)
    pr["seconds"] = time.time() - t
    pr["evaluations"] = ev.count
    json.dump(pr, open(OUT + "probe.json", "w"), indent=1)
    ev.close()
    print("evaluations", ev.count, "seconds", round(pr["seconds"]))
    for p, ms in pr["effects"].items():
        print(f"{p:11}", "  ".join(f"{m}:{v['grad']:+.2f}({v['agree']:.2f})" for m, v in ms.items()))
    tab = RC.knowledge_table(pr, None)
    print({p: (round(v['dS'], 2) if v['dS'] is not None else None) for p, v in tab.items()})
