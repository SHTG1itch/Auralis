from dataclasses import replace
import tempfile
import unittest
from pathlib import Path

import numpy as np
from scipy.signal import fftconvolve, sosfilt

from auralis.calibration import fit_eq
from auralis.catalog import bundled_catalog, catalog_match
from auralis.dsp import Filter, compile_sos
from auralis.preferences import estimate, new_pair, practice_signal, render_pair
from auralis.profiles import Library
from auralis.resonance import (Room, alignment_delays, analyze_impulse, deconvolve, optimize_placement,
                               room_eq, sweep)


class ResearchWorkflowTest(unittest.TestCase):
    def test_calibration_on_licensed_references(self):
        entries, targets = bundled_catalog()
        self.assertEqual(len(entries), 3)
        self.assertIsNotNone(catalog_match("HD600"))
        self.assertIsNone(catalog_match("WH-1000XM4C"))
        for entry in entries.values():
            with self.subTest(model=entry.name):
                result = fit_eq(entry.reference, targets[entry.target_id])
                self.assertLess(result.after, result.before)
                self.assertGreater(result.coverage, 0.98)
                self.assertEqual(len(entry.reference.source_hash), 64)

    def test_modes_placement_and_alignment(self):
        room = Room((6, 4, 3))
        modes = room.modes()
        self.assertEqual(modes[0].order, (1, 0, 0))
        self.assertAlmostEqual(modes[0].frequency, room.sound_speed / 12)
        self.assertAlmostEqual(float(room.pressure(modes[0], (3, 1, 1))), 0)
        self.assertEqual(alignment_delays(2, 5), (3, 0))
        left, right = (1.3, 0.5, 1), (4.7, 0.5, 1)
        seats = [(3, 2.65, 1), (2, 2.8, 1)]
        current, candidates = optimize_placement(room, left, right, seats)
        self.assertLess(candidates[0].score, current.score)
        self.assertAlmostEqual(candidates[0].left[0] + candidates[0].right[0], room.dimensions[0])
        excluded = (0.9, 1.0, 3.5, 1.8)
        _, alternatives = optimize_placement(room, left, right, seats, exclusions=[excluded])
        for candidate in alternatives:
            for x, y, _ in (candidate.left, candidate.right):
                self.assertFalse(excluded[0] <= x <= excluded[2] and excluded[1] <= y <= excluded[3])

    def test_sweep_recovers_arrival_and_relative_echo(self):
        rate = 48_000
        excitation = sweep(rate, 1)
        ir = np.zeros(rate // 2)
        ir[12_000] = 0.7
        ir[13_000] = 0.2
        data = fftconvolve(excitation, ir)
        result = deconvolve(excitation, data, rate)
        self.assertAlmostEqual(result.arrival_ms, 250, delta=0.05)
        self.assertAlmostEqual(result.impulse[13000] / result.impulse[12000], 0.2 / 0.7, delta=0.005)
        analyzed = analyze_impulse(ir[12000:], rate, "zero time impulse")
        self.assertAlmostEqual(analyzed.arrival_ms, 0, delta=0.05)
        reference = result.curve
        f = reference.frequency
        response = 5 * np.exp(-((np.log(f / 94))**2) / 0.17)
        room = room_eq([replace(reference, db=response), replace(reference, db=response + 3)])
        self.assertLess(room.after, room.before)
        self.assertTrue(all(band.gain <= 1.5 and band.frequency <= 300 for band in room.filters))

    def test_listening_levels_model_and_local_reset(self):
        rate = 48_000
        rng = np.random.default_rng(844)
        ideal = np.array([2.3, -1.6, 1.0, -2.5])
        data = []
        for _ in range(48):
            pair = new_pair(data, rng)
            a, b = np.asarray(pair["a"]), np.asarray(pair["b"])
            choice = "A" if np.sum((a - ideal)**2) < np.sum((b - ideal)**2) else "B"
            data.append(dict(pair, choice=choice))
        score = estimate(data)
        self.assertGreater(score.held_out, 0)
        self.assertGreater(score.accuracy, score.baseline)
        self.assertEqual(tuple(np.sign(score.theta)), tuple(np.sign(ideal)))
        audio = render_pair(practice_signal(rate, seconds=1), rate, data[0])
        weighting = compile_sos((Filter(1682, 0.7, 4, "high_shelf"), Filter(38, 0.5, 0, "high_pass")), rate)
        rms = [np.mean(sosfilt(weighting, samples, axis=0)**2) for samples in audio]
        self.assertAlmostEqual(float(10 * np.log10(rms[0] / rms[1])), 0, delta=0.01)
        with tempfile.TemporaryDirectory() as location:
            db = Library(Path(location) / "data.sqlite3")
            for trial in data:
                db.record_trial("device", "room", trial)
            db.record_trial("another", "room", data[0])
            self.assertEqual(len(db.trials("device", "room")), len(data))
            db.reset_trials("device", "room")
            self.assertEqual(db.trials("device", "room"), [])
            self.assertEqual(len(db.trials("another", "room")), 1)


if __name__ == "__main__":
    unittest.main()
