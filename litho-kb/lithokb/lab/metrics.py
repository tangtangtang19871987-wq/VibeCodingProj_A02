"""Lithography metrics: EPE at edge evaluation points (sub-pixel, along the edge normal), process-variation band,
mask complexity and mask-rule violations.

EPE   for every target edge segment (every second pixel edge, away from corners) the aerial image is sampled along
      the edge normal with bilinear interpolation; the printed edge is the threshold crossing nearest the target
      edge. EPE > 0: the feature prints larger than drawn. No crossing within +-D: |EPE| = D (missing / bridging).
PVB   per evaluation point, the spread (max - min) of EPE over process corners (defocus x dose); averaged.
"""
from __future__ import annotations

import numpy as np


def edge_points(t: np.ndarray, px: float, step: int = 2):
    """(x, y, nx, ny) of evaluation points on target edges (nm, outward normal), corners excluded."""
    n = t.shape[0]
    pts = []
    # vertical edges between columns j and j+1 (periodic)
    right = np.roll(t, -1, axis=1)
    for j in range(n):
        col = t[:, j] != right[:, j]
        ys = np.where(col)[0]
        runs = np.split(ys, np.where(np.diff(ys) != 1)[0] + 1) if len(ys) else []
        for r in runs:
            for k, i in enumerate(r[1:-1]):
                if k % step:
                    continue
                nx = 1.0 if t[i, j] else -1.0       # outward: from feature (1) to background (0)
                pts.append(((j + 1) * px, (i + 0.5) * px, nx, 0.0))
    down = np.roll(t, -1, axis=0)
    for i in range(n):
        row = t[i, :] != down[i, :]
        xs = np.where(row)[0]
        runs = np.split(xs, np.where(np.diff(xs) != 1)[0] + 1) if len(xs) else []
        for r in runs:
            for k, j in enumerate(r[1:-1]):
                if k % step:
                    continue
                ny = 1.0 if t[i, j] else -1.0
                pts.append(((j + 0.5) * px, (i + 1) * px, 0.0, ny))
    return np.array(pts) if pts else np.zeros((0, 4))


def bilinear(I: np.ndarray, x: np.ndarray, y: np.ndarray, px: float) -> np.ndarray:
    n = I.shape[0]
    gx, gy = x / px - 0.5, y / px - 0.5
    x0, y0 = np.floor(gx).astype(int), np.floor(gy).astype(int)
    fx, fy = gx - x0, gy - y0
    x0m, y0m, x1m, y1m = x0 % n, y0 % n, (x0 + 1) % n, (y0 + 1) % n
    return (I[y0m, x0m] * (1 - fx) * (1 - fy) + I[y0m, x1m] * fx * (1 - fy) +
            I[y1m, x0m] * (1 - fx) * fy + I[y1m, x1m] * fx * fy)


def epe(I: np.ndarray, pts: np.ndarray, threshold: float, px: float, reach: float = 40.0, step: float = 0.5) -> np.ndarray:
    d = np.arange(-reach, reach + 1e-9, step)
    X = pts[:, 0:1] + pts[:, 2:3] * d[None]
    Y = pts[:, 1:2] + pts[:, 3:4] * d[None]
    f = bilinear(I, X, Y, px) - threshold            # > 0 inside the printed feature
    out = np.empty(len(pts))
    for k in range(len(pts)):
        s = f[k]
        idx = np.where((s[:-1] > 0) & (s[1:] <= 0))[0]   # inside -> outside crossings along the outward normal
        if len(idx) == 0:
            out[k] = reach if s[len(s) // 2] > 0 else -reach
            continue
        c = d[idx] + step * s[idx] / (s[idx] - s[idx + 1])  # linear interpolation of the crossing
        out[k] = c[np.argmin(np.abs(c))]
    return out


def perimeter(b: np.ndarray, px: float) -> float:
    return px * float((b != np.roll(b, 1, 0)).sum() + (b != np.roll(b, 1, 1)).sum())


def _dilate(b):
    out = b.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            out |= np.roll(np.roll(b, dy, 0), dx, 1)
    return out


def _erode(b):
    return ~_dilate(~b)


def mrc_violations(mask: np.ndarray) -> int:
    """Pixels changed by a 3x3 opening (features narrower than 3 px) or closing (spaces narrower than 3 px)."""
    opened = _dilate(_erode(mask))
    closed = _erode(_dilate(mask))
    return int((opened != mask).sum() + (closed != mask).sum())


__all__ = ["edge_points", "epe", "bilinear", "perimeter", "mrc_violations"]
