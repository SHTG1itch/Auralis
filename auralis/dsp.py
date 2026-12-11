"""Stable reference SOS design shared by fitting, plotting and the native player."""

from dataclasses import dataclass
from math import cos, isfinite, pi, sin, sqrt

import numpy as np


MAX_FILTERS = 24


@dataclass(frozen=True)
class Filter:
    frequency: float
    q: float
    gain: float
    kind: str = "bell"

    def sos(self, rate: int) -> list[float]:
        if self.kind not in {"bell", "low_shelf", "high_shelf", "low_pass", "high_pass"}:
            raise ValueError("Unknown filter type")
        if not all(isfinite(x) for x in (self.frequency, self.q, self.gain)):
            raise ValueError("Filter values must be finite")
        if not (20 <= self.frequency <= min(20_000, 0.45 * rate)
                and 0.3 <= self.q <= 6 and -12 <= self.gain <= 6):
            raise ValueError("Frequency, Q or gain outside safe bounds at this sample rate")

        omega = 2 * pi * self.frequency / rate
        c = cos(omega)
        alpha = sin(omega) / (2 * self.q)
        a = 10 ** (self.gain / 40)
        if self.kind == "bell":
            b0, b1, b2 = 1 + alpha * a, -2 * c, 1 - alpha * a
            a0, a1, a2 = 1 + alpha / a, -2 * c, 1 - alpha / a
        elif self.kind in {"low_pass", "high_pass"}:
            sign = 1 if self.kind == "low_pass" else -1
            b0 = b2 = (1 - sign * c) / 2
            b1 = sign * 2 * b0
            a0, a1, a2 = 1 + alpha, -2 * c, 1 - alpha
        else:
            # Limit shelf slope to S <= 1 to avoid resonant overshoot.
            beta = 2 * sqrt(a) * sin(omega) / sqrt(2)
            sign = 1 if self.kind == "low_shelf" else -1
            p, m = a + 1, a - 1
            b0 = a * (p - sign * m * c + beta)
            b1 = sign * 2 * a * (m - sign * p * c)
            b2 = a * (p - sign * m * c - beta)
            a0 = p + sign * m * c + beta
            a1 = -sign * 2 * (m + sign * p * c)
            a2 = p + sign * m * c - beta
        a1, a2 = a1 / a0, a2 / a0
        # Schur stability test for a real second-order denominator.
        if not (abs(a2) < 1 and 1 + a1 + a2 > 0 and 1 - a1 + a2 > 0):
            raise ValueError("Filter poles must be inside the unit circle")
        return [b0 / a0, b1 / a0, b2 / a0, 1.0, a1, a2]


def compile_sos(filters: tuple[Filter, ...], rate: int) -> np.ndarray:
    if not 8_000 <= rate <= 384_000 or len(filters) > MAX_FILTERS:
        raise ValueError("Unsupported sample rate or filter count")
    return np.asarray([band.sos(rate) for band in filters], dtype=np.float64).reshape(-1, 6)


def response_db(sos: np.ndarray, frequency: np.ndarray, rate: int) -> np.ndarray:
    transfer = np.ones_like(frequency, dtype=np.complex128)
    z = np.exp(-2j * pi * frequency / rate)
    for b0, b1, b2, _, a1, a2 in sos:
        transfer *= (b0 + z * (b1 + z * b2)) / (1 + z * (a1 + z * a2))
    return 20 * np.log10(np.maximum(abs(transfer), 1e-12))


def safe_preamp(sos: np.ndarray, rate: int, requested: float = -3.0) -> float:
    if not isfinite(requested) or not -60 <= requested <= 0:
        raise ValueError("Preamp must be between −60 and 0 dB")
    grid = np.r_[0, np.geomspace(5, rate / 2, 4096)]
    peak = max(0.0, float(np.max(response_db(sos, grid, rate))))
    return min(requested, -1.0 - peak)
