"""Litho lab: imaging physics, adjoint gradients and ILT (numpy only, no model calls)."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lithokb.lab import ilt  # noqa: E402
from lithokb.lab import metrics as MX  # noqa: E402
from lithokb.lab import patterns as P  # noqa: E402
from lithokb.lab.sim import Optics, Simulator  # noqa: E402


def contrast(sim, t):
    row = sim.intensity(t.astype(float))[64]
    return (row.max() - row.min()) / (row.max() + row.min())


class TestImaging(unittest.TestCase):
    def test_clear_field_and_adjoint_gradient(self):
        sim = Simulator(Optics())
        self.assertAlmostEqual(float(sim.intensity(np.ones((128, 128))).mean()), 1.0, places=9)
        rng = np.random.default_rng(1)
        m = rng.random((128, 128)) * 0.6 + 0.2
        T = P.LAYOUTS["line_ends_gap48"]().astype(float)

        def loss(mm, z=25.0):
            I, E = sim.intensity(mm, z, 1.0, return_fields=True)
            Z = sim.resist(I, 30)
            return float(((Z - T) ** 2).mean()), I, E, Z
        _, I, E, Z = loss(m)
        g = sim.grad_mask(2 * (Z - T) * 30 * Z * (1 - Z) / Z.size, E, 25.0)
        for i, j in [(3, 7), (64, 64), (120, 33)]:
            mp, mm = m.copy(), m.copy()
            mp[i, j] += 1e-4
            mm[i, j] -= 1e-4
            fd = (loss(mp)[0] - loss(mm)[0]) / 2e-4
            self.assertAlmostEqual(g[i, j], fd, delta=1e-6 * max(1e-3, abs(fd)) + 1e-12)

    def test_resolution_limit_follows_lambda_over_na_one_plus_sigma(self):
        t = P.lines(width=4, pitch=8)  # 8 px per period: exactly periodic; the pitch is scanned through the pixel size
        for na, so in ((1.35, 0.9), (0.9, 0.9)):
            res = [8 * px for px in np.arange(6.0, 20.0, 0.25)
                   if contrast(Simulator(Optics(na=na, sigma_out=so, px=float(px))), t) > 0.02]
            theory = 193.0 / (na * (1 + so))
            self.assertLess(abs(min(res) - theory) / theory, 0.08, (na, min(res), theory))

    def test_larger_na_loses_more_to_defocus(self):
        shifts = []
        for na in (0.9, 1.35):
            s = Simulator(Optics(na=na))
            t = P.isolated_line(width=16)
            pts = MX.edge_points(t, 8.0)
            e0 = MX.epe(s.intensity(t.astype(float), 0.0), pts, 0.3, 8.0)
            e1 = MX.epe(s.intensity(t.astype(float), 80.0), pts, 0.3, 8.0)
            shifts.append(abs(float(np.mean(e1 - e0))))
        self.assertGreater(shifts[1], shifts[0])


class TestILT(unittest.TestCase):
    def test_ilt_beats_no_opc_and_recipe_knobs_act(self):
        sim = Simulator(Optics())
        t = P.LAYOUTS["line_ends_gap48"]()
        base = ilt.no_opc(sim, t)
        r = ilt.run(sim, t, {"iterations": 25})
        self.assertLess(r["epe_p95"], base["epe_p95"] / 3)          # line-end shortening corrected
        r_tv = ilt.run(sim, t, {"iterations": 25, "tv": 0.3})
        self.assertLess(r_tv["mrc"], r["mrc"])                       # TV regularisation: fewer rule violations


class TestTaskBinding(unittest.TestCase):
    """kc.task on a synthetic program: nothing in the binding layer may depend on the lab."""

    @staticmethod
    def toy():
        from lithokb.kc.task import TaskSpec
        # instances of two kinds: for kind "a" raising x lowers err, for kind "b" it raises it
        def ev(inst, prm):
            k = 1.0 if inst.startswith("a") else -1.0
            err = 5.0 - k * 2.0 * prm["x"] + 0.5 * prm["y"] + (0.0 if inst.startswith("a") else 3.0)
            return {"err": err, "spread": 1.0 + 0.2 * prm["y"]}
        return TaskSpec(name="toy", description="a toy program", objective=lambda m: m["err"] + 0.5 * m["spread"],
                        params={"x": {"low": 0.0, "high": 1.0, "default": 0.5, "doc": "first knob"},
                                "y": {"low": 0.0, "high": 1.0, "default": 0.5, "doc": "second knob", "unit": "1"}},
                        metrics={"err": {"doc": "edge placement error", "unit": "nm"}, "spread": {"doc": "spread"}},
                        evaluate=ev, train=["a1", "a2", "b1", "b2"])

    def test_generic_pipeline(self):
        import shutil
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_lkb import fresh_kb
        from lithokb.kc import objects as O
        from lithokb.kc import task as T
        from lithokb.kc.registry import Registry
        kb = fresh_kb()
        try:
            spec = self.toy()
            reg = Registry.load(kb)
            self.assertEqual(T.candidates(reg, "err edge placement error")[0], "EPE")
            b = T.ground(kb, spec)                                    # offline: exact names only
            self.assertEqual(b["grounding"]["err"], None)
            added = T.extend(kb, spec, b)                            # ungrounded items become task-local symbols
            self.assertIn("toy_err", added)
            self.assertEqual(Registry.load(kb).symbols["toy_err"]["kind"], "length")   # kind from the declared unit
            # signed paths: x -> A (+), A -> toy_err (-)  => x lowers err; conflicting paths give no sign
            g = {"x": ["same", "toy_x"], "y": ["same", "toy_y"], "err": ["same", "toy_err"], "spread": None}
            edges = {("toy_x", "A"): [(1, "f1")], ("A", "toy_err"): [(-1, "f2")],
                     ("toy_y", "toy_err"): [(1, "f3")], ("toy_y", "B"): [(1, "f4")], ("B", "toy_err"): [(-1, "f5")]}
            te = {(t["param"], t["metric"]): t for t in T.text_effects(kb, spec, g, edges=edges)}
            self.assertEqual(te[("x", "err")]["sign"], -1)
            self.assertEqual(te[("x", "err")]["paths"][0], ["f1", "f2"])
            self.assertIsNone(te[("y", "err")]["sign"])
            self.assertTrue(te[("y", "err")]["conflict"])
            # objective derivative is computed from the program's objective, not copied
            dS = T.objective_grad(spec, {"err": 5.0, "spread": 1.0})
            self.assertAlmostEqual(dS["err"], 1.0, places=6)
            self.assertAlmostEqual(dS["spread"], 0.5, places=6)
            # measurement: x has opposite effects on the two kinds -> averaged, it is not reliable knowledge
            ev = T.Evaluator(spec)
            pr = T.probe(ev, spec)
            self.assertLess(pr["effects"]["x"]["err"]["agree"], 0.67)
            self.assertGreater(pr["effects"]["y"]["err"]["grad"], 0)
            objs = T.measured_objects(spec, b["grounding"], pr, {"simulator": "toy"})
            self.assertTrue(objs)
            for o in objs:
                r = O.admit(kb, o, "lab", source="measured")
                self.assertTrue(r["ok"], r["errors"])
            back = T.measured_from_store(O.load_all(kb), spec)
            self.assertIn("err", back["y"])
            # text effects never read measured objects back
            self.assertFalse(any(o.get("source") == "measured" for o in T.usable_objects(kb)))
            # conditioning on the instance: an instance like the "a" kind gets the "a" sign for x
            r0 = ev.many([("a9", spec.default())])[0]
            eff, w = T.conditioned_effects(spec, pr, r0)
            self.assertLess(eff["x"]["err"]["grad"], 0)
            self.assertGreater(w["a1"], w["b1"])
            res = T.s_guided_conditioned(T.Evaluator(spec), spec, "a9", 5, pr)
            self.assertLess(res["best"], r0["score"])
            # global knowledge cannot use x at all (its sign is not reliable on average)
            kt = T.knowledge_table(spec, pr["baseline"], {p: {m: v for m, v in ms.items() if m != "score"}
                                                          for p, ms in pr["effects"].items()}, [])
            self.assertIsNone(kt["table"]["x"]["dS"])
        finally:
            shutil.rmtree(kb.root)

    def test_lab_tasks_declare_no_knowledge(self):
        from lithokb.lab import tasks
        import inspect
        src = inspect.getsource(tasks)
        for sym in ("reg_weight", "learning_rate", "EPE\"", "NA\"", "momentum_term"):
            self.assertNotIn(sym, src)                               # task code never names knowledge-base symbols
        for f in tasks.TASKS.values():
            spec = f()
            self.assertTrue(all(s.get("doc") for s in {**spec.params, **spec.metrics}.values()))