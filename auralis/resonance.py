"""Rectangular room predictions, sweep analysis and conservative room EQ."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from math import pi, sqrt

import numpy as np

from .calibration import fit_eq
from .curves import Curve


@dataclass(frozen=True)
class Mode:
    order: tuple[int, int, int]
    frequency: float

    @property
    def kind(self):
        return ("Axial", "Tangential", "Oblique")[np.count_nonzero(self.order) - 1]


@dataclass(frozen=True)
class Room:
    dimensions: tuple[float, float, float] = (5.2, 3.8, 2.55)
    temperature: float = 20
    absorption: tuple[float, ...] = (0.16, 0.16, 0.2, 0.2, 0.3, 0.12)

    def __post_init__(self):
        if len(self.dimensions) != 3 or not all(1 <= value <= 30 for value in self.dimensions):
            raise ValueError("Room dimensions must be between 1 and 30 m")
        if not -10 <= self.temperature <= 50:
            raise ValueError("Temperature must be between −10 and 50 °C")
        if len(self.absorption) != 6 or not all(0 <= value <= 1 for value in self.absorption):
            raise ValueError("Enter six surface absorption coefficients between 0 and 1")

    @property
    def sound_speed(self):
        return 331.3 * sqrt(1 + self.temperature / 273.15)

    def modes(self, maximum=250):
        if not 20 <= maximum <= 350:
            raise ValueError("Mode frequency limit must be 20–350 Hz")
        size = np.asarray(self.dimensions)
        limit = 2 * maximum / self.sound_speed
        orders = np.asarray(list(product(*(range(int(length * limit) + 1) for length in size))))[1:]
        if not len(orders):
            return []
        frequencies = self.sound_speed / 2 * np.linalg.norm(orders / size, axis=1)
        indexes = np.argsort(frequencies, kind="stable")
        return [Mode(tuple(map(int, orders[i])), float(frequencies[i])) for i in indexes if frequencies[i] <= maximum]

    def pressure(self, mode, points):
        return np.prod(np.cos(np.asarray(points) * np.asarray(mode.order) * pi / self.dimensions), axis=-1)

    def reflections(self, speaker, ear, toe=0):
        self.validate_point(speaker)
        self.validate_point(ear)
        source = np.asarray(speaker)
        ear = np.asarray(ear)
        paths = [("Direct", source, 1.0)]
        for wall, length in enumerate(self.dimensions):
            for side in (0, 1):
                image = source.copy()
                image[wall] = 2 * side * length - image[wall]
                paths.append((f"{'XYZ'[wall]}{'+' if side else '−'} wall", image,
                              sqrt(1 - self.absorption[2 * wall + side])))
        facing = np.array([np.sin(np.radians(toe)), np.cos(np.radians(toe)), 0])
        arrivals = []
        for name, image, coefficient in paths:
            direction = ear - image
            distance = max(float(np.linalg.norm(direction)), 0.08)
            directivity = 0.55 + 0.45 * np.clip(float(direction @ facing) / distance, 0, 1)
            arrivals.append((name, 1000 * distance / self.sound_speed, coefficient * directivity / distance))
        return sorted(arrivals, key=lambda arrival: arrival[1])

    def sabine(self):
        x, y, z = self.dimensions
        area = float(np.dot(self.absorption, (y*z, y*z, x*z, x*z, x*y, x*y)))
        return 0.161 * x * y * z / area if area else None

    def validate_point(self, point):
        if len(point) != 3 or not all(0 <= p <= length for p, length in zip(point, self.dimensions)):
            raise ValueError("Speaker and listener positions must be inside the room")


@dataclass(frozen=True)
class Candidate:
    left: tuple[float, float, float]
    right: tuple[float, float, float]
    listener: tuple[float, float, float]
    score: float
    seat_variation: float
    method: str


def optimize_placement(room, left, right, seats, clearance=0.3, shift_limit=0.7, exclusions=()):
    """Keep the stereo pair symmetric and translate the given seats together."""
    from scipy.optimize import differential_evolution, minimize

    seats = np.asarray(seats, dtype=float)
    if seats.ndim != 2 or seats.shape[1] != 3 or not len(seats) or len(seats) > 12:
        raise ValueError("Supply 1–12 listening positions")
    for point in [left, right, *seats]:
        room.validate_point(point)
    width, depth, height = room.dimensions
    if len(exclusions) > 12 or any(not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= depth)
                                   for x0, y0, x1, y1 in exclusions):
        raise ValueError("Furniture zones need ordered x0, y0, x1, y1 coordinates inside the room")
    if not 0.1 <= clearance < min(width, depth) / 4 or not 0 <= shift_limit <= 2:
        raise ValueError("Clearance or listener shift is outside room bounds")
    if min(left[2], right[2], *seats[:, 2]) < 0.1 or max(left[2], right[2], *seats[:, 2]) > height - 0.1:
        raise ValueError("Keep the sources and listeners at least 10 cm from the floor and ceiling")
    x = (width / 2, depth / 2)
    center = seats.mean(axis=0)
    left_shift = max(-shift_limit, clearance - np.min(seats[:, 0]))
    right_shift = min(shift_limit, width - clearance - np.max(seats[:, 0]))
    back_shift = max(-shift_limit, clearance - np.min(seats[:, 1]))
    front_shift = min(shift_limit, depth - clearance - np.max(seats[:, 1]))
    limits = [(0.25, x[0] - clearance), (clearance, x[1]), (left_shift, right_shift), (back_shift, front_shift)]
    if any(a > b for a, b in limits):
        raise ValueError("No placement can satisfy the specified clearance")
    # Keep the modeled low-frequency band tractable for unusually large spaces.
    modes = room.modes(180)[:384]
    modal_orders = np.asarray([m.order for m in modes], dtype=float).reshape(-1, 3)
    modal_freq = np.asarray([m.frequency for m in modes])
    grid = np.geomspace(30, 180, 64)
    wave = 2 * pi * grid / room.sound_speed
    ratio = grid[None, :] / modal_freq[:, None]
    decay = room.sabine() or 1.2
    width_hz = np.clip(2.2 / decay, 2, 25)
    basis = 0.1 * (width_hz / modal_freq[:, None]) / (1 - ratio**2 + 1j * ratio * width_hz / modal_freq[:, None])
    extent = np.asarray(room.dimensions)
    cos_k = modal_orders * pi / extent
    reflection_gain = np.sqrt(1 - np.asarray(room.absorption))

    def inside_furniture(points):
        return sum(x0 <= p[0] <= x1 and y0 <= p[1] <= y1 for x0, y0, x1, y1 in exclusions for p in points)

    def evaluate(values, label=""):
        offset, speaker_y, dx, dy = values
        a = np.array([x[0] - offset, speaker_y, left[2]])
        b = np.array([x[0] + offset, speaker_y, right[2]])
        if label == "Current":
            a, b = np.asarray(left), np.asarray(right)
        shift = np.array([dx, dy, 0])
        ears = seats + shift
        ear_modes = np.cos(ears[:, None, :] * cos_k).prod(axis=-1)
        H = np.zeros((len(seats), len(grid)))
        penalties = []
        for source in (a, b):
            source_modes = np.cos(source * cos_k).prod(axis=-1)
            distance = np.maximum(np.linalg.norm(ears - source, axis=1), 0.08)
            direct = np.exp(-1j * distance[:, None] * wave) / distance[:, None]
            reflections = np.zeros_like(direct)
            for axis in range(3):
                for side in range(2):
                    image = source.copy()
                    image[axis] = 2 * side * extent[axis] - image[axis]
                    lag = np.maximum(np.linalg.norm(ears - image, axis=1), 0.08)
                    amplitude = reflection_gain[axis * 2 + side] / lag
                    reflections += amplitude[:, None] * np.exp(-1j * lag[:, None] * wave)
                    early = np.exp(-(lag - distance) * 1000 / room.sound_speed / 12)
                    penalties.append(amplitude * distance * early)
            coupling = np.einsum("sm,mf->sf", ear_modes * source_modes, basis, optimize=False)
            pressure = direct + 0.24 * reflections + coupling
            H += abs(pressure)**2
        db = 10 * np.log10(np.maximum(H, 1e-9))
        normalized = db - float(np.mean(db))
        spread = float(np.mean(np.std(normalized, axis=0)))
        dip = float(np.mean(np.maximum(0, -3 - normalized)))
        closest = min(np.linalg.norm(ears - a, axis=1).min(), np.linalg.norm(ears - b, axis=1).min())
        score = (np.sqrt(np.mean(normalized**2)) + 0.6 * spread + 0.8 * dip
                 + 1000 * (inside_furniture([a, b, *ears]) if label != "Current" else 0)
                 + 0.5 * np.mean(penalties) + 40 * max(0, 0.7 - closest))
        return Candidate(tuple(a), tuple(b), tuple(center + shift), float(score), spread, label)

    def objective(values):
        return evaluate(values).score

    start = np.asarray([abs(right[0] - left[0]) / 2, (left[1] + right[1]) / 2, 0, 0])
    grid_best = min(product(*(np.linspace(a, b, 4) for a, b in limits)), key=objective)
    evolution = differential_evolution(objective, limits, seed=835, popsize=5,
                                       maxiter=18, polish=False).x
    seed = min((grid_best, evolution), key=objective)
    local = minimize(objective, seed, bounds=limits, method="L-BFGS-B", options={"maxiter": 25}).x
    options = [evaluate(grid_best, "Grid"), evaluate(evolution, "Differential evolution"),
               evaluate(local, "Local refinement")]
    feasible = []
    for candidate in options:
        final_seats = seats + np.asarray(candidate.listener) - center
        if not inside_furniture([candidate.left, candidate.right, *final_seats]):
            feasible.append(candidate)
    if not feasible:
        raise ValueError("No tested placement avoids the furniture zones within the allowed movement")
    return evaluate(start, "Current"), sorted(feasible, key=lambda candidate: candidate.score)


def sweep(rate=48_000, seconds=4, level_db=-30, low=30, high=18_000):
    from scipy.signal.windows import tukey

    if not 8_000 <= rate <= 192_000 or not 1 <= seconds <= 10 or not -55 <= level_db <= -18:
        raise ValueError("Use a 1–10 s low-level sweep at −55 to −18 dBFS")
    if not 15 <= low < high <= 0.45 * rate:
        raise ValueError("Sweep limits must be within the supported audio band")
    t = np.arange(round(rate * seconds)) / rate
    time_constant = seconds / np.log(high / low)
    phase = 2 * pi * low * time_constant * np.expm1(t / time_constant)
    return (np.sin(phase) * tukey(len(t), 0.045) * 10 ** (level_db / 20)).astype(np.float32)


@dataclass(frozen=True)
class Measurement:
    impulse: np.ndarray
    rate: int
    arrival_ms: float
    noise_dbfs: float | None
    rt60: float | None
    curve: Curve
    decay_db: np.ndarray
    warnings: tuple[str, ...]


def deconvolve(excitation, recording, rate, low=30, high=18_000):
    from scipy.fft import irfft, next_fast_len, rfft, rfftfreq

    excitation, recording = np.asarray(excitation), np.asarray(recording)
    if not 8_000 <= rate <= 192_000 or not 15 <= low < high <= 0.45 * rate:
        raise ValueError("Unsupported sweep rate or frequency limits")
    if excitation.ndim != 1 or recording.ndim != 1 or not rate <= len(excitation) <= 10 * rate:
        raise ValueError("Use a mono sweep and mono recording")
    if not len(excitation) <= len(recording) <= 20 * rate:
        raise ValueError("Capture must contain the complete sweep and decay tail")
    if not np.isfinite(excitation).all() or not np.isfinite(recording).all() or np.max(abs(recording)) < 1e-6:
        raise ValueError("The microphone capture is silent or invalid")
    pre_roll = recording[:rate // 6]
    noise = float(np.sqrt(np.mean(pre_roll**2)))
    noise_dbfs = 20 * np.log10(max(noise, 1e-12))
    length = next_fast_len(len(excitation) + len(recording))
    signal = rfft(excitation, length)
    capture = rfft(recording, length)
    power = abs(signal)**2
    floor = max(float(power.max()) * 1e-7, noise**2 * len(excitation))
    f = rfftfreq(length, 1 / rate)
    window = np.clip((f - low / 2) / (low / 2), 0, 1) * np.clip((1.2 * high - f) / (0.2 * high), 0, 1)
    impulse = irfft(capture * np.conj(signal) / (power + floor) * window, length)
    end = min(len(impulse), len(recording) - len(excitation) + rate // 8)
    return analyze_impulse(impulse[:end], rate, "Auralis exponential sweep", float(noise_dbfs),
                           reference_limits=(low, high), clipped=bool(np.max(abs(recording)) >= 0.995))


def analyze_impulse(impulse, rate, source, noise_dbfs=None, reference_limits=None, clipped=False):
    from scipy.fft import next_fast_len, rfft, rfftfreq

    impulse = np.asarray(impulse, dtype=float)
    if not (8_000 <= rate <= 192_000 and impulse.ndim == 1 and rate // 8 <= len(impulse) <= 20 * rate
            and np.isfinite(impulse).all() and np.max(abs(impulse)) > 1e-8):
        raise ValueError("Use a finite mono impulse at least 125 ms long")
    absolute = abs(impulse)
    peak = int(np.argmax(absolute))
    arrival = peak
    # Look for the first substantial local maximum shortly before the strongest arrival.
    begin = max(1, peak - rate // 40)
    if peak > begin:
        envelope = absolute[begin:peak]
        earlier = np.flatnonzero((envelope >= 0.24 * absolute[peak])
                                 & (envelope >= absolute[begin - 1:peak - 1])
                                 & (envelope >= absolute[begin + 1:peak + 1]))
        if len(earlier):
            arrival = begin + int(earlier[0])
    response = impulse[arrival:min(arrival + 3 * rate, len(impulse))]
    if len(response) < rate // 8:
        raise ValueError("Insufficient decay tail after the main impulse")
    tail = response[-max(128, len(response) // 8):]
    noise_power = float(np.mean(tail**2))
    e = np.cumsum(response[::-1]**2)[::-1] - noise_power * np.arange(len(response), 0, -1)
    energy = np.maximum(e, 1e-20)
    decay_db = 10 * np.log10(energy / energy[0])
    rt60 = None
    warnings = ["Timing is relative to the input file or capture start unless independently referenced"]
    if clipped:
        warnings.append("Microphone capture clipped; repeat at lower level")
    dynamic = 10 * np.log10(max(energy[0] / max(noise_power * len(response), 1e-20), 1e-20))
    decay_points = np.flatnonzero((decay_db <= -5) & (decay_db >= -25))
    if dynamic >= 28 and len(decay_points) >= rate // 100:
        slope, intercept = np.polyfit(decay_points / rate, decay_db[decay_points], 1)
        if slope < 0 and np.std(decay_db[decay_points] - (slope * decay_points / rate + intercept)) < 2:
            rt60 = float(-60 / slope)
    if rt60 is None:
        warnings.append("Insufficient clean decay for a T20 extrapolation")
    windowed = response.copy()
    fade = min(len(windowed) // 8, rate // 12)
    if fade:
        windowed[-fade:] *= np.linspace(1, 0, fade)
    # Retain a small log curve rather than the original audio or a full FFT.
    length = next_fast_len(max(len(windowed), rate))
    f = rfftfreq(length, 1 / rate)
    low, high = reference_limits or (20, min(20_000, 0.45 * rate))
    grid = np.geomspace(low, high, 512)
    magnitude = np.interp(grid, f, abs(rfft(windowed, length)))
    db = 20 * np.log10(np.maximum(magnitude, 1e-12))
    db -= np.median(db[(grid >= 80) & (grid <= 300)])
    curve = Curve("Room impulse response", grid, db, "Room relative", "relative", "room", source,
                  "User measurement", sha256(impulse.tobytes()).hexdigest(), mode="Speaker in room")
    stride = max(1, len(decay_db) // 1200)
    return Measurement(impulse, rate, arrival / rate * 1000, noise_dbfs, rt60, curve, decay_db[::stride], tuple(warnings))


def room_eq(curves, tilt=-1, rate=48_000):
    if not curves or not -3 <= tilt <= 1:
        raise ValueError("Select room measurements and a tilt between −3 and +1 dB/octave")
    if any(curve.form != "room" or curve.convention != "relative" for curve in curves):
        raise ValueError("Room EQ requires relative room responses")
    grid = np.geomspace(max(20, *(c.frequency[0] for c in curves)), min(300, *(c.frequency[-1] for c in curves)), 192)
    if grid[-1] < 2 * grid[0] or grid[-1] <= 80:
        raise ValueError("Room measurements have insufficient common bass coverage")
    readings = np.asarray([np.interp(np.log(grid), np.log(c.frequency), c.db) for c in curves])
    readings -= np.mean(readings[:, grid >= 80], axis=1, keepdims=True)
    mean = 10 * np.log10(np.mean(10 ** (readings / 10), axis=0))
    variable = np.std(readings, axis=0) if len(curves) > 1 else None
    hashes = sha256("".join(c.source_hash for c in curves).encode()).hexdigest()
    metadata = dict(rig="Room average", convention="relative", form="room", source="Auralis room analysis",
                    license="User measurement", mode="Speaker in room", source_hash=hashes)
    measured = Curve("Listening seats", grid, mean, uncertainty=variable, **metadata)
    target = Curve("Room house curve", grid, tilt * np.log2(grid / 150), **metadata)
    return fit_eq(measured, target, rate, 5, room=True)


def alignment_delays(left_ms, right_ms):
    if not all(np.isfinite((left_ms, right_ms))) or min(left_ms, right_ms) < 0:
        raise ValueError("Enter referenced, nonnegative arrivals")
    anchor = max(left_ms, right_ms)
    delays = (anchor - left_ms, anchor - right_ms)
    if max(delays) > 30:
        raise ValueError("The arrival difference exceeds the 30 ms delay limit")
    return delays
