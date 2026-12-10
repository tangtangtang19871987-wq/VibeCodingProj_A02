"""A compact lithography simulator: partially coherent scalar imaging (Abbe), a threshold resist, and the adjoint
gradient of any intensity-based loss with respect to the mask. numpy only.

Model
  grid      N x N pixels of `px` nm, periodic (a unit cell of a periodic layout)
  mask      transmission m(x) in [0, 1] (1 = clear)
  source    annular / conventional / dipole, sampled at points s with weights w_s (sum 1); sigma in pupil units
  pupil     P(f) = circ(|f| <= NA/lambda) * exp(i * pi * lambda * z * |f|^2)    (z: defocus, paraxial phase)
  imaging   E_s = ifft2( P(f + f_s) * fft2(m) ),   I = dose * sum_s w_s |E_s|^2   (clear field: I = dose)
  resist    printed where I >= t; for optimisation a sigmoid Z = 1 / (1 + exp(-a (I - t)))

Adjoint (used by ILT): for a loss L(I) with G = dL/dI,
  dL/dm = sum_s w_s * 2 * dose * Re( ifft2( conj(P_s) * fft2( G * E_s ) ) )
which is checked against finite differences in the tests.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class Optics:
    wavelength: float = 193.0      # nm
    na: float = 1.35
    sigma_in: float = 0.6
    sigma_out: float = 0.9
    source: str = "annular"        # annular | conventional | dipole
    source_step: float = 0.15      # sampling step of the source grid (pupil units)
    threshold: float = 0.30        # resist threshold (intensity relative to clear field)
    resist_steepness: float = 60.0
    px: float = 8.0                # nm per pixel
    n: int = 128                   # grid size

    def key(self) -> tuple:
        return (self.wavelength, self.na, self.sigma_in, self.sigma_out, self.source, self.source_step, self.px, self.n)


@dataclass
class Simulator:
    optics: Optics = field(default_factory=Optics)

    def __post_init__(self):
        o = self.optics
        f = np.fft.fftfreq(o.n, d=o.px)
        self.fx, self.fy = np.meshgrid(f, f, indexing="xy")
        self.fc = o.na / o.wavelength
        pts = []
        r = np.arange(-1.0, 1.0 + 1e-9, o.source_step)
        for sx in r:
            for sy in r:
                rho = float(np.hypot(sx, sy))
                if o.source == "annular" and o.sigma_in - 1e-9 <= rho <= o.sigma_out + 1e-9:
                    pts.append((sx, sy))
                elif o.source == "conventional" and rho <= o.sigma_out + 1e-9:
                    pts.append((sx, sy))
                elif o.source == "dipole" and o.sigma_in - 1e-9 <= abs(sx) <= o.sigma_out + 1e-9 and abs(sy) <= 0.2 + 1e-9:
                    pts.append((sx, sy))
        if not pts:
            pts = [(0.0, 0.0)]
        self.src = np.array(pts) * self.fc
        self.w = np.full(len(pts), 1.0 / len(pts))
        self._pupils: dict = {}

    def pupils(self, defocus: float = 0.0) -> np.ndarray:
        """Shifted pupils P(f + f_s) for every source point, shape (S, N, N); cached per defocus."""
        k = round(float(defocus), 6)
        if k not in self._pupils:
            o = self.optics
            out = np.empty((len(self.src),) + self.fx.shape, dtype=complex)
            for i, (sx, sy) in enumerate(self.src):
                gx, gy = self.fx + sx, self.fy + sy
                r2 = gx * gx + gy * gy
                out[i] = (r2 <= self.fc ** 2) * np.exp(1j * np.pi * o.wavelength * defocus * r2)
            self._pupils[k] = out
        return self._pupils[k]

    def fields(self, mask: np.ndarray, defocus: float = 0.0) -> np.ndarray:
        M = np.fft.fft2(mask)
        return np.fft.ifft2(self.pupils(defocus) * M[None], axes=(-2, -1))

    def intensity(self, mask: np.ndarray, defocus: float = 0.0, dose: float = 1.0, return_fields: bool = False):
        E = self.fields(mask, defocus)
        I = dose * np.tensordot(self.w, (E.real ** 2 + E.imag ** 2), axes=1)
        return (I, E) if return_fields else I

    def grad_mask(self, G: np.ndarray, E: np.ndarray, defocus: float = 0.0, dose: float = 1.0) -> np.ndarray:
        """dL/dm for G = dL/dI, given the fields E of the forward pass."""
        P = self.pupils(defocus)
        X = np.fft.ifft2(np.conj(P) * np.fft.fft2(G[None] * E, axes=(-2, -1)), axes=(-2, -1))
        return 2.0 * dose * np.tensordot(self.w, X.real, axes=1)

    def resist(self, I: np.ndarray, steepness: float | None = None) -> np.ndarray:
        a = steepness or self.optics.resist_steepness
        return 1.0 / (1.0 + np.exp(-a * (I - self.optics.threshold)))


__all__ = ["Optics", "Simulator"]
