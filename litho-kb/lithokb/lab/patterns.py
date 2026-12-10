"""Manhattan test layouts on a periodic N x N pixel cell (1 = clear feature that should print).

Sizes are in pixels (8 nm by default), chosen around the ArF immersion regime (lambda 193 nm, NA 1.35):
dense lines at 128 nm pitch (k1 ~ 0.45), line ends, elbows, contacts, isolated features. A train / test split is
used by the recipe benchmark: knowledge is built on the train layouts and applied to unseen test layouts.
"""
from __future__ import annotations

import numpy as np


def _blank(n):
    return np.zeros((n, n), dtype=bool)


def rect(t, x, y, w, h):
    t[y:y + h, x:x + w] = True
    return t


def lines(n=128, width=8, pitch=16, length=None, x0=0):
    t = _blank(n)
    for x in range(x0, n, pitch):
        rect(t, x, (n - (length or n)) // 2, width, length or n)
    return t


def line_ends(n=128, width=8, gap=6, pitch=24):
    t = _blank(n)
    half = (n - gap) // 2
    for x in range(4, n - width, pitch):
        rect(t, x, 0, width, half)
        rect(t, x, half + gap, width, n - half - gap)
    return t


def contacts(n=128, size=9, pitch=24, stagger=False):
    t = _blank(n)
    for j, y in enumerate(range(4, n - size, pitch)):
        off = (pitch // 2) if (stagger and j % 2) else 0
        for x in range(4 + off, n - size, pitch):
            rect(t, x, y, size, size)
    return t


def elbow(n=128, width=8):
    t = _blank(n)
    for k in range(3):
        o = 24 + 22 * k
        rect(t, o, o, n - 2 * o + 8, width)
        rect(t, o, o, width, n - 2 * o + 8)
    return t


def isolated_line(n=128, width=8):
    t = _blank(n)
    return rect(t, n // 2 - width // 2, 16, width, n - 32)


def t_junction(n=128, width=8):
    t = _blank(n)
    rect(t, 16, 40, n - 32, width)
    rect(t, n // 2 - width // 2, 40, width, 64)
    rect(t, 16, 92, n - 32, width)
    return t


def comb(n=128, width=7, pitch=18):
    t = _blank(n)
    rect(t, 10, 10, n - 20, width)
    for x in range(14, n - 14, pitch):
        rect(t, x, 10, width, 70)
    return t


def jog(n=128, width=8):
    t = _blank(n)
    rect(t, 30, 10, width, 50)
    rect(t, 30, 52, 30, width)
    rect(t, 52, 52, width, 66)
    rect(t, 80, 10, width, 108)
    return t


def mixed(n=128):
    t = _blank(n)
    rect(t, 12, 20, n - 24, 8)
    for x in range(16, n - 16, 26):
        rect(t, x, 64, 10, 10)
    rect(t, 12, 100, 60, 8)
    return t


LAYOUTS = {
    "dense_lines_128": lambda: lines(width=8, pitch=16),
    "semi_dense_lines_192": lambda: lines(width=8, pitch=24),
    "line_ends_gap48": lambda: line_ends(gap=6),
    "contacts_72_pitch192": lambda: contacts(size=9, pitch=24),
    "elbows": elbow,
    "isolated_line": isolated_line,
    "t_junction": t_junction,
    "comb": comb,
    "jog": jog,
    "mixed": mixed,
    "staggered_contacts": lambda: contacts(size=9, pitch=26, stagger=True),
    "line_ends_gap64": lambda: line_ends(gap=8, pitch=26),
}
LAYOUTS.update({  # a second set of unseen test layouts (variants of other widths, pitches and gaps)
    "lines_80_pitch256": lambda: lines(width=10, pitch=32),
    "contacts_64_pitch256": lambda: contacts(size=8, pitch=32),
    "line_ends_gap40": lambda: line_ends(gap=5, width=7, pitch=22),
    "elbows_narrow": lambda: elbow(width=7),
    "comb_wide": lambda: comb(width=8, pitch=22),
    "t_junction_wide": lambda: t_junction(width=10),
})
TEST2 = ["lines_80_pitch256", "contacts_64_pitch256", "line_ends_gap40", "elbows_narrow", "comb_wide", "t_junction_wide"]
TRAIN = ["dense_lines_128", "line_ends_gap48", "contacts_72_pitch192", "elbows", "t_junction", "jog"]
TEST = ["semi_dense_lines_192", "isolated_line", "comb", "mixed", "staggered_contacts", "line_ends_gap64"]



def random_clip(seed: int, n: int = 128) -> np.ndarray:
    """A procedurally generated Manhattan clip (3-7 bars of random width, length, position and orientation,
    overlaps merge into L/T shapes). Used as fresh held-out instances that no method was designed on."""
    rng = np.random.default_rng(seed)
    t = _blank(n)
    for _ in range(int(rng.integers(3, 8))):
        w = int(rng.integers(6, 13))
        L = int(rng.integers(20, 101))
        if rng.random() < 0.5:
            x, y = int(rng.integers(8, n - 8 - w)), int(rng.integers(8, max(9, n - 8 - L)))
            rect(t, x, y, w, min(L, n - 8 - y))
        else:
            x, y = int(rng.integers(8, max(9, n - 8 - L))), int(rng.integers(8, n - 8 - w))
            rect(t, x, y, min(L, n - 8 - x), w)
    return t


TEST3 = [f"random_clip_{s}" for s in range(1000, 1012)]
for _s in range(1000, 1012):
    LAYOUTS[f"random_clip_{_s}"] = (lambda s=_s: random_clip(s))

__all__ = ["LAYOUTS", "TRAIN", "TEST", "TEST2", "TEST3", "lines", "contacts", "line_ends", "random_clip"]
