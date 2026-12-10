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
