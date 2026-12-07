"""Log-frequency comparison and bounded, deterministic parametric fitting."""

from dataclasses import dataclass
from hashlib import sha256

import numpy as np

from .curves import Curve
from .dsp import Filter, compile_sos, response_db, safe_preamp


BANDS = ((20, 80), (80, 250), (250, 1000), (1000, 4000), (4000, 8000), (8000, 20000))


def rms(values, weights) -> float:
    return float(np.sqrt(np.average(np.square(values), weights=weights)))


@dataclass(frozen=True)
class Fit:
    filters: tuple[Filter, ...]
    frequency: np.ndarray
    reference: np.ndarray
    target: np.ndarray
    corrected: np.ndarray
    weights: np.ndarray
    offset: float
    before: float
    after: float
    octave: float
    preamp: float
    coverage: float
    warnings: tuple[str, ...]
    uncertainty_db: np.ndarray | None = None

    @property
    def bands(self):
        for low, high in BANDS:
            indexes = (self.frequency >= low) & (self.frequency < high)
            if indexes.any():
                before = np.average((self.target - self.reference)[indexes], weights=self.weights[indexes])
                after = np.average((self.target - self.corrected)[indexes], weights=self.weights[indexes])
                yield low, high, float(before), float(after)


def fit_eq(measurement: Curve, target: Curve, rate: int = 48_000, count: int = 6,
           room: bool = False, regularize: bool = True) -> Fit:
    from scipy.ndimage import gaussian_filter1d
    from scipy.optimize import least_squares, lsq_linear

    for key in ("rig", "convention", "form"):
        if getattr(measurement, key).casefold() != getattr(target, key).casefold():
            raise ValueError(f"Incompatible {key} between measurement and target")
    if not 1 <= count <= 10 or not 8_000 <= rate <= 384_000:
        raise ValueError("Unsupported sample rate or EQ fit size")
    if room != (measurement.form == "room"):
        raise ValueError("Room curves require low-frequency fitting and a room target")
    band_low, band_high = 20, 300 if room else min(20_000, 0.45 * rate)
    low = max(band_low, measurement.frequency[0], target.frequency[0])
    high = min(band_high, measurement.frequency[-1], target.frequency[-1])
    if high < low * 2:
        raise ValueError("Need at least one octave of overlapping response")
    f = np.geomspace(low, high, 192)
    log_f = np.log(f)
    warnings = []
    weights = np.ones_like(f)
    curves = []
    for curve in (measurement, target):
        knots = np.log(curve.frequency)
        curves.append(np.interp(log_f, knots, curve.db))
        gap = np.diff(knots)[np.clip(np.searchsorted(knots, log_f) - 1, 0, len(knots) - 2)]
        weights /= np.maximum(1, gap / (np.log(2) / 3))
        if curve.uncertainty is not None:
            weights /= 1 + np.square(np.interp(log_f, knots, curve.uncertainty) / 2)
    if measurement.uncertainty is None:
        warnings.append("Reference measurement uncertainty was not supplied")
    if measurement.mode.casefold() in {"unknown", "unspecified", ""} and not room:
        warnings.append("Reference operating mode is unverified")
    ref, goal = curves
    weights *= np.clip(f / 45, 0.35, 1)
    if not room:
        weights *= np.clip(6500 / f, 0.2, 1)
    weights /= 1 + np.square(np.maximum(0, gaussian_filter1d(ref, 3) - ref) / 3)
    mid = (f >= (80 if room else 300)) & (f <= (240 if room else 1000))
    if mid.sum() < 8:
        mid = (f > np.quantile(f, 0.3)) & (f < np.quantile(f, 0.7))
        warnings.append("Limited alignment-band coverage; used central overlap")
    offset = float(np.average((goal - ref)[mid], weights=weights[mid]))
    ref = ref + offset
    desired = goal - ref
    before = rms(desired, weights)

    min_q, max_q = 0.3, 4 if room else 6
    min_gain, max_gain = (-9, 1.5) if room else (-12, 6)
    root_weight = np.sqrt(weights / np.mean(weights))
    grid = np.geomspace(low, high, count + 2)[1:-1]

    def bell_response(centers, qs, gains):
        # Evaluate the complex SOS response in parallel during optimization.
        omega = 2 * np.pi * centers[:, None] / rate
        c = np.cos(omega)
        alpha = np.sin(omega) / (2 * qs[:, None])
        a = 10 ** (gains[:, None] / 40)
        z = np.exp(-2j * np.pi * f / rate)
        middle = 1 - 2 * c * z + z * z
        edge = alpha * (1 - z * z)
        return np.sum(20 * np.log10(abs((middle + edge * a) / (middle + edge / a))), axis=0)

    basis = np.stack([bell_response(np.array([center]), np.ones(1), np.ones(1)) for center in grid], axis=1)
    octave_gains = lsq_linear(basis * root_weight[:, None], desired * root_weight,
                             bounds=(min_gain, max_gain)).x
    octave_response = bell_response(grid, np.ones(count), octave_gains)
    octave = rms(desired - octave_response, weights)
    default = np.column_stack((np.log(grid), np.zeros(count), octave_gains)).ravel()
    bounds = (np.tile([np.log(low), np.log(min_q), min_gain], count),
              np.tile([np.log(high), np.log(max_q), max_gain], count))

    def decode(values):
        log_center, log_q, gains = values.reshape(-1, 3).T
        return np.clip(np.exp(log_center), low, high), np.clip(np.exp(log_q), min_q, max_q), gains

    def residual(values):
        centers, qs, gains = decode(values)
        predicted = bell_response(centers, qs, gains)
        if not regularize:
            return root_weight * (predicted - desired)
        return np.r_[root_weight * (predicted - desired), 0.65 * gains,
                     1.4 * np.maximum(gains, 0), 3.0 * np.diff(predicted, n=2)]

    smoothed = gaussian_filter1d(desired, 4)
    candidates = list(np.argsort(abs(smoothed) * root_weight)[::-1])
    picked = []
    for index in candidates:
        if all(abs(log_f[index] - log_f[other]) > np.log(2) / 2 for other in picked):
            picked.append(index)
            if len(picked) == count:
                break
    peak_seed = default.reshape(-1, 3).copy()
    peak_seed[:len(picked), 0] = log_f[picked]
    peak_seed[:len(picked), 2] = np.clip(smoothed[picked], min_gain, max_gain)
    zero = default.copy()
    zero[2::3] = 0
    best = min((zero, default), key=lambda p: np.linalg.norm(residual(p)))
    for seed in (default, peak_seed.ravel()):
        trial = least_squares(residual, seed, bounds=bounds, max_nfev=55, ftol=1e-5, x_scale="jac").x
        if np.linalg.norm(residual(trial)) < np.linalg.norm(residual(best)):
            best = trial
    filters = tuple(sorted((Filter(float(center), float(q), float(gain))
                            for center, q, gain in zip(*decode(best)) if abs(gain) >= 0.05),
                           key=lambda band: band.frequency))
    sos = compile_sos(filters, rate)
    corrected = ref + response_db(sos, f, rate)
    after = rms(goal - corrected, weights)
    if after >= before:
        filters, sos, corrected, after = (), compile_sos((), rate), ref, before
    coverage = float(np.log(high / low) / np.log(band_high / band_low))
    if coverage < 0.8:
        warnings.append("Reference and target have limited overlap")
    uncertainty = None if measurement.uncertainty is None else np.interp(log_f, np.log(measurement.frequency),
                                                                         measurement.uncertainty)
    return Fit(filters, f, ref, goal, corrected, weights, offset, before, after, octave,
               safe_preamp(sos, rate), coverage, tuple(warnings), uncertainty)


def demo_curves(rate=48_000):
    f = np.geomspace(20, min(20_000, 0.45 * rate), 384)
    base = 3 / (1 + (f / 140) ** 2) - 2 * np.log10(np.maximum(f, 2000) / 2000)
    filters = (Filter(75, 1.2, 5.0), Filter(550, 0.9, -4.2), Filter(3100, 2.4, 5.5))
    deviation = response_db(compile_sos(filters, rate), f, rate)
    meta = dict(rig="Auralis simulation", convention="relative", form="synthetic",
                source="Generated Auralis demonstration", license="Synthetic", mode="Simulated")
    curves = []
    for name, db in (("Simulated headphones", base + deviation + 83), ("Demo target", base)):
        curves.append(Curve(name, f, db, **meta, source_hash=sha256(np.c_[f, db].tobytes()).hexdigest()))
    return tuple(curves)
