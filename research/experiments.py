"""Reproducible numerical experiments. Run with python -m research.experiments."""

from dataclasses import replace
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from scipy.fft import irfft, rfft, rfftfreq
from scipy.signal import fftconvolve
from scipy.signal.windows import tukey
from scipy.special import expit

from auralis.calibration import demo_curves, fit_eq, rms
from auralis.catalog import bundled_catalog
from auralis.dsp import Filter, compile_sos, response_db
from auralis.preferences import TEMPERATURE, estimate, new_pair
from auralis.profiles import Preset
from auralis.resonance import Room, deconvolve, optimize_placement, room_eq, sweep


RATE = 48_000
SEED = 6122


def calibration():
    entries, targets = bundled_catalog()
    cases = [(row.name, row.reference, targets[row.target_id]) for row in entries.values()]
    cases.append(("Synthetic broad deviations", *demo_curves()))
    _, goal = demo_curves()
    # A reproducible narrow null where attempting full inversion is undesirable.
    f = goal.frequency
    null = -22 * np.exp(-0.5 * (np.log(f / 1130) / 0.028)**2)
    cases.append(("Synthetic narrow null", replace(goal, db=goal.db + 80 + null), goal))
    results = []
    for name, measurement, target in cases:
        regular = fit_eq(measurement, target)
        free = fit_eq(measurement, target, regularize=False)
        results.append(dict(case=name, bypass_db=regular.before, octave_db=regular.octave,
                            regularized_db=regular.after, residual_only_db=free.after,
                            coverage=regular.coverage, preamp_db=regular.preamp,
                            largest_boost_db=max((item.gain for item in regular.filters), default=0),
                            residual_over_octave=regular.after > regular.octave,
                            source_hash=measurement.source_hash))
    return results


def repeated_placements():
    rng = np.random.default_rng(SEED)
    reference, goal = demo_curves()
    f = reference.frequency
    unreliable = np.clip(f / 3000 - 0.7, 0.03, 2.0)
    # Smooth per-placement variation, with a changing seal at low frequencies.
    knots = np.linspace(np.log(f[0]), np.log(f[-1]), 19)
    values = []
    for _ in range(18):
        slope = rng.normal(0, 2.1) / (1 + (f / 90)**2)
        shape = np.interp(np.log(f), knots, rng.standard_normal(len(knots))) * unreliable
        values.append(reference.db + slope + shape)
    values = np.array(values)
    mean, uncertainty = values[:12].mean(axis=0), values[:12].std(axis=0, ddof=1)
    observed = replace(reference, db=mean, uncertainty=uncertainty)
    weighted = fit_eq(observed, goal)
    equally_reliable = fit_eq(replace(observed, uncertainty=None), goal)
    holdout = []
    log_grid = np.log(weighted.frequency)
    for placement in values[12:]:
        reading = np.interp(log_grid, np.log(f), placement) + weighted.offset
        error = weighted.target - reading
        plain = response_db(compile_sos(equally_reliable.filters, RATE), weighted.frequency, RATE)
        result = weighted.corrected - weighted.reference
        holdout.append([rms(error, weighted.weights), rms(error - result, weighted.weights),
                        rms(error - plain, weighted.weights)])
    bootstrap = np.stack([values[rng.integers(0, 12, 12)].mean(axis=0) for _ in range(250)])
    lo, hi = np.quantile(bootstrap, (0.025, 0.975), axis=0)
    errors = np.asarray(holdout)
    return dict(seed=SEED, training_placements=12, held_out_placements=6,
                held_out_columns=["bypass", "weighted PEQ", "PEQ without measured uncertainty"],
                median_rms_db=np.median(errors, axis=0).tolist(), worst_rms_db=errors.max(axis=0).tolist(),
                bootstrap_mean_ci_width_db={str(band): float(np.interp(np.log(band), np.log(f), hi - lo))
                                            for band in (50, 500, 5000, 15000)})


def finite_difference():
    c = Room().sound_speed
    width, depth = 5.0, 4.0
    results = []
    for cells in ((40, 32), (80, 64)):
        nx, ny = cells
        dx, dy = width / nx, depth / ny
        dt = 0.92 / (c * np.sqrt(dx**-2 + dy**-2))
        x = (np.arange(nx) + 0.5) / nx
        y = (np.arange(ny) + 0.5) / ny
        # Excite a single known eigenmode per run. Repeated edge values enforce zero normal gradient.
        for i, j in ((1, 0), (1, 2), (5, 3), (12, 8)):
            expected = c / 2 * np.hypot(i / width, j / depth)
            present = np.cos(i * np.pi * x)[:, None] * np.cos(j * np.pi * y)[None, :]
            past = present.copy()
            n = round(1.25 / dt)
            probe = np.empty(n)
            start = perf_counter()
            for step in range(n):
                down = np.pad(present, 1, mode="edge")
                xx = (down[:-2, 1:-1] + down[2:, 1:-1] - 2 * present) / dx**2
                yy = (down[1:-1, :-2] + down[1:-1, 2:] - 2 * present) / dy**2
                past, present = present, 2 * present - past + (c * dt)**2 * (xx + yy)
                probe[step] = present[0, 0]
            spectrum = abs(rfft(probe * np.hanning(n), n=8 * n))
            frequencies = rfftfreq(8 * n, dt)
            actual = frequencies[np.argmax(spectrum[1:]) + 1]
            results.append(dict(cells=list(cells), mode=[i, j], analytic_hz=float(expected),
                                fdtd_hz=float(actual), error_pct=float(100 * (actual - expected) / expected),
                                cfl=0.92, compute_s=perf_counter() - start))
    return results


def room_placement():
    room = Room((5.2, 3.8, 2.55))
    left, right = (1.5, .75, 1.0), (3.7, .75, 1.0)
    seats = [(2.6, 2.6, 1.15), (2.1, 2.6, 1.15), (3.1, 2.6, 1.15)]
    current, options = optimize_placement(room, left, right, seats)
    source = sweep(RATE, 2)
    rir = np.zeros(2 * RATE)
    raw = np.loadtxt(Path(__file__).with_name("fixtures") / "room_impulse.csv", delimiter=",", skiprows=1)
    path = [(int(index), float(amplitude)) for index, amplitude in raw]
    for index, amplitude in path:
        rir[index] = amplitude
    rng = np.random.default_rng(SEED)
    recording = fftconvolve(source, rir)
    data = deconvolve(source, recording + rng.normal(0, 4e-6, size=len(recording)), RATE)
    responses = []
    grid = data.curve.frequency
    for center, gain in ((92, 8), (88, 10), (96, 7)):
        db = data.curve.db + gain * np.exp(-0.5 * (np.log(grid / center) / 0.26)**2)
        responses.append(replace(data.curve, db=db))
    fit = room_eq(responses)
    return dict(sabine_rt60_s=room.sabine(), initial_score=current.score, initial_variance_db=current.seat_variation,
                candidates=[dict(method=p.method, score=p.score, seat_variation_db=p.seat_variation)
                            for p in options], sweep_arrival_ms=data.arrival_ms, known_arrival_ms=250.0,
                measured_echo_ratios=[float(data.impulse[index] / data.impulse[path[0][0]]) for index, _ in path],
                known_echo_ratios=[value / path[0][1] for _, value in path], noise_dbfs=data.noise_dbfs,
                multi_seat_before_db=fit.before, multi_seat_predicted_db=fit.after)


def partitioned(signal, impulse, block=256):
    """Uniform frequency-domain delay line with overlap-add, for research comparisons."""
    parts = (len(impulse) + block - 1) // block
    taps = np.pad(impulse, (0, parts * block - len(impulse))).reshape(parts, block)
    filters = rfft(taps, n=2 * block, axis=1)
    history = np.zeros_like(filters)
    count = len(signal) + len(impulse) - 1
    blocks = (count + block - 1) // block
    feed = np.pad(signal, (0, blocks * block - len(signal))).reshape(blocks, block)
    output = np.empty(blocks * block)
    tail = np.zeros(block)
    order = np.arange(parts)
    for start, chunk in enumerate(feed):
        head = start % parts
        history[head] = rfft(chunk, n=2 * block)
        response = irfft(np.sum(history[(head - order) % parts] * filters, axis=0), n=2 * block)
        output[start * block:(start + 1) * block] = response[:block] + tail
        tail = response[block:]
    return output[:count]


def inverse_comparison():
    h = np.zeros(512)
    h[[0, 32, 96, 375]] = [0.76, -0.41, 0.26, 0.09]
    n = 8192
    f = rfftfreq(n, 1 / RATE)
    H = rfft(h, n)
    regularization = 0.025 * (1 + (f / 9000)**2)
    inverse = np.conj(H) / (abs(H)**2 + regularization)
    inverse *= np.minimum(1, 10**(5 / 20) / np.maximum(abs(inverse), 1e-12))
    length, delay = 1536, 768
    kernel = np.roll(irfft(inverse, n), delay)[:length] * tukey(length, 0.35)
    realized = rfft(kernel, n)
    headroom = min(1, 10**(5 / 20) / float(np.max(abs(realized))))
    kernel *= headroom
    realized *= headroom
    band = np.geomspace(20, 20000, 240)
    db = np.interp(band, f, 20 * np.log10(abs(H)))
    from hashlib import sha256
    from auralis.curves import Curve

    metadata = dict(rig="Synthetic transfer", convention="relative", form="synthetic", source="Research fixture",
                    license="Synthetic", mode="Simulated", source_hash=sha256(h.tobytes()).hexdigest())
    reference = Curve("Mixed-phase impulse", band, db, **metadata)
    peq = fit_eq(reference, replace(reference, db=np.zeros_like(db)))
    fir_db = np.interp(peq.frequency, f, 20 * np.log10(np.maximum(abs(realized * H), 1e-12))) + peq.offset
    noise = np.random.default_rng(SEED).standard_normal(RATE * 2)
    start = perf_counter()
    computed = partitioned(noise, kernel)
    elapsed = perf_counter() - start
    expected = fftconvolve(noise, kernel)
    return dict(bypass_db=peq.before, peq_db=peq.after, fir_db=rms(fir_db, peq.weights),
                fir_delay_ms=delay * 1000 / RATE, fir_block_ms=256 * 1000 / RATE,
                realized_maximum_gain_db=float(20 * np.log10(np.max(abs(realized)))),
                max_partition_error=float(np.max(abs(computed - expected))), compute_s=elapsed)


def preference_trials():
    rng = np.random.default_rng(SEED)
    listener = np.array([2.3, -1.6, 1.0, -2.5])
    outputs = []
    for random_listener in (False, True):
        trials = []
        for _ in range(80):
            trial = new_pair(trials, rng)
            a, b = np.asarray(trial["a"]), np.asarray(trial["b"])
            logit = (np.sum((b - listener)**2) - np.sum((a - listener)**2)) / (2 * TEMPERATURE)
            preferred = "A" if rng.random() < (0.5 if random_listener else expit(logit)) else "B"
            trials.append(dict(trial, choice=preferred))
        result = estimate(trials)
        outputs.append(dict(random_listener=random_listener, model_db=result.theta.tolist(),
                            uncertainty_db=result.uncertainty.tolist(), held_out=result.held_out,
                            accuracy=result.accuracy, flat_target_baseline=result.baseline, majority_baseline=result.majority))
    return outputs


def imported_comparison(checkout):
    """Fit the same aligned input using a separately installed AutoEq optimizer."""
    sys.path.insert(0, str(checkout.resolve()))
    try:
        from autoeq.peq import PEQ
    finally:
        sys.path.pop(0)
    entries, targets = bundled_catalog()
    results = []
    for entry in entries.values():
        fit = fit_eq(entry.reference, targets[entry.target_id], RATE, 6)
        desired = fit.target - fit.reference
        options = dict(optimizer=dict(min_f=20, max_f=20_000, max_time=3.0),
                       filter_defaults=dict(min_fc=20, max_fc=20_000, min_q=0.3, max_q=6, min_gain=-12, max_gain=6),
                       filters=[dict(type="PEAKING") for _ in range(6)])
        competitor = PEQ.from_dict(options, fit.frequency, RATE, desired)
        competitor.optimize()
        exported = "\n".join(f"Filter {i}: ON PK Fc {p.fc:.6f} Hz Gain {p.gain:.6f} dB Q {p.q:.6f}"
                             for i, p in enumerate(competitor.filters, 1))
        imported = Preset.from_peq(exported, "AutoEq benchmark")
        sos, preamp = imported.pipeline(RATE)
        results.append(dict(case=entry.name, auralis_db=fit.after,
                            autoeq_db=rms(desired - response_db(sos, fit.frequency, RATE), fit.weights),
                            autoeq_preamp_db=preamp))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--autoeq-checkout", type=Path, help="Optional pinned upstream source checkout")
    args = parser.parse_args()
    result = dict(calibration=calibration(), placement_uncertainty=repeated_placements(),
                  fdtd=finite_difference(), room=room_placement(), fir=inverse_comparison(),
                  preference=preference_trials())
    if args.autoeq_checkout:
        result["autoeq"] = imported_comparison(args.autoeq_checkout)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
