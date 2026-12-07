"""Independent, level-matched pairwise preference learning."""

from dataclasses import dataclass

import numpy as np

from .dsp import Filter, compile_sos, response_db


NAMES = ("Bass", "Warmth", "Presence", "Treble")
COLORS = ((100.0, 0.7, "low_shelf"), (300.0, 0.8, "bell"),
          (2300.0, 0.85, "bell"), (5200.0, 0.7, "high_shelf"))
TEMPERATURE = 4.0
RIDGE = 0.25


def tone_filters(vector):
    values = np.asarray(vector, dtype=float)
    if values.shape != (4,) or not np.isfinite(values).all() or np.max(abs(values)) > 4:
        raise ValueError("Tone controls need four gains between −4 and +4 dB")
    return tuple(Filter(f, q, float(gain), typ) for (f, q, typ), gain in zip(COLORS, values) if abs(gain) > 0.025)


def tone_target(base, vector, rate=48_000):
    from dataclasses import replace
    from hashlib import sha256

    bands = tone_filters(vector)
    valid = base.frequency <= 0.45 * rate
    frequency = base.frequency[valid]
    uncertainty = None if base.uncertainty is None else base.uncertainty[valid]
    db = base.db[valid] + response_db(compile_sos(bands, rate), frequency, rate)
    source_hash = sha256(base.source_hash.encode() + np.asarray(vector, dtype="<f8").tobytes()).hexdigest()
    return replace(base, name=f"{base.name} + tone", frequency=frequency, db=db,
                   uncertainty=uncertainty, source_hash=source_hash)


def new_pair(history, rng):
    trials = [trial for trial in history if trial.get("choice") != "skip"]
    held_out = len(trials) % 5 == 4 and bool(trials)
    if held_out:
        recent = [t for t in trials[-4:] if not t.get("held_out") and t.get("choice") in {"A", "B"}]
        repeat_index = len(trials) // 5
        sample = recent[repeat_index % len(recent)] if recent else None
        if sample is not None:
            a, b = np.asarray(sample["a"]), np.asarray(sample["b"])
        else:
            held_out = False
    if not held_out:
        midpoint = estimate(trials).theta
        axis = len(trials) % 5 % 4
        difference = np.zeros(4)
        difference[axis] = 2
        a = np.clip(midpoint + difference, -4, 4)
        b = np.clip(midpoint - difference, -4, 4)
    if rng.integers(2):
        a, b = b, a
    return {"a": a.tolist(), "b": b.tolist(), "held_out": held_out}


@dataclass(frozen=True)
class Estimate:
    theta: np.ndarray
    uncertainty: np.ndarray
    trials: int
    held_out: int
    accuracy: float | None
    baseline: float | None
    majority: float | None


def estimate(trials):
    usable = [t for t in trials if t.get("choice") in {"A", "B", "indifferent"}]
    if not usable:
        return Estimate(np.zeros(4), np.full(4, 1 / np.sqrt(RIDGE)), 0, 0, None, None, None)
    from scipy.optimize import minimize
    from scipy.special import expit

    a = np.asarray([t["a"] for t in usable], dtype=float)
    b = np.asarray([t["b"] for t in usable], dtype=float)
    delta = (a - b) / TEMPERATURE
    # A fixed quadratic cost anchors the logit when both options lie to one side of the ideal.
    offset = (np.sum(b*b, axis=1) - np.sum(a*a, axis=1)) / (2 * TEMPERATURE)
    outcome = np.asarray([{"A": 1., "B": 0., "indifferent": 0.5}[t["choice"]] for t in usable])
    train = np.asarray([not t.get("held_out", False) for t in usable])
    design, bias, y = delta[train], offset[train], outcome[train]

    def objective(theta):
        logit = design @ theta + bias
        loss = np.sum(np.logaddexp(0, logit) - y * logit) + RIDGE / 2 * (theta @ theta)
        derivative = design.T @ (expit(logit) - y) + RIDGE * theta
        return loss, derivative

    theta = minimize(objective, np.zeros(4), jac=True, bounds=[(-4, 4)] * 4, method="L-BFGS-B").x
    probs = expit(design @ theta + bias)
    hessian = (design.T * (probs * (1 - probs))) @ design + RIDGE * np.eye(4)
    uncertainty = np.sqrt(np.diag(np.linalg.inv(hessian)))
    test = ~train & (outcome != 0.5)
    count = int(test.sum())

    def accuracy(logits):
        matches = np.where(logits == 0, 0.5, (logits > 0) == (outcome[test] > 0.5))
        return float(np.mean(matches)) if count else None

    majority = float(np.mean(y)) - 0.5 if len(y) else 0
    return Estimate(theta, uncertainty, int(train.sum()), count, accuracy(delta[test] @ theta + offset[test]),
                    accuracy(offset[test]), accuracy(np.full(count, majority)))


def practice_signal(rate=48_000, seconds=5, seed=126):
    rng = np.random.default_rng(seed)
    n = round(rate * seconds)
    t = np.arange(n) / rate
    white = rng.normal(size=n)
    f = np.fft.rfftfreq(n, 1 / rate)
    pink = np.fft.irfft(np.fft.rfft(white) / np.sqrt(np.maximum(f, 35)), n)
    music = sum(np.sin(2 * np.pi * note * t) / (index + 1)
                for index, note in enumerate([110, 164.81, 220, 261.63, 329.63, 392.0]))
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 1.6 * t)**2
    x = (0.77 * pink / np.max(abs(pink)) + 0.23 * music / np.max(abs(music))) * envelope
    return x.astype(np.float32)


def render_pair(source, rate, pair, base=()):
    from scipy.signal import sosfilt

    sample = np.asarray(source, dtype=np.float32)
    if sample.ndim == 1:
        sample = np.column_stack((sample, sample))
    if (sample.ndim != 2 or sample.shape[1] not in (1, 2) or not len(sample)
            or len(sample) > 12 * rate or not np.isfinite(sample).all()):
        raise ValueError("Use a finite mono/stereo excerpt no longer than 12 seconds")
    if rate < 16_000:
        raise ValueError("Listening trials require at least 16 kHz")
    if sample.shape[1] == 1:
        sample = np.repeat(sample, 2, axis=1)
    weighting = compile_sos((Filter(1682, 0.7, 4, "high_shelf"), Filter(38, 0.5, 0, "high_pass")), rate)
    variants = []
    for key in ("a", "b"):
        audio = sosfilt(compile_sos(base + tone_filters(pair[key]), rate), sample, axis=0) \
            if base or any(pair[key]) else sample.copy()
        ramp = min(rate // 50, len(audio) // 2)
        if ramp:
            audio[:ramp] *= np.linspace(0, 1, ramp)[:, None]
            audio[-ramp:] *= np.linspace(1, 0, ramp)[:, None]
        level = float(np.sqrt(np.mean(sosfilt(weighting, audio, axis=0)**2)))
        if level < 1e-6:
            raise ValueError("The listening excerpt is silent")
        variants.append(audio / level)
    common = min(10 ** (-25 / 20), 10 ** (-12 / 20) / max(np.max(abs(x)) for x in variants))
    return tuple(np.ascontiguousarray(audio * common, dtype=np.float32) for audio in variants)
