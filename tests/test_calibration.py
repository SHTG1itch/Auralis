import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np
from scipy.signal import sosfilt

from auralis.calibration import demo_curves, fit_eq
from auralis.curves import read_curve
from auralis.dsp import Filter, compile_sos, response_db, safe_preamp
from auralis.profiles import Library, Preset, model_candidates


class CalibrationTest(unittest.TestCase):
    def test_fit_reduces_error_and_reports_bands(self):
        measurement, target = demo_curves()
        result = fit_eq(measurement, target)
        self.assertLess(result.after, result.before / 3)
        self.assertGreater(result.before, 2)
        self.assertEqual(len(list(result.bands)), 6)
        self.assertEqual(result.coverage, 1)
        self.assertEqual(result.filters, fit_eq(measurement, target).filters)

    def test_recovers_offset_and_rejects_incompatible_curves(self):
        _, target = demo_curves()
        result = fit_eq(replace(target, db=target.db + 71), target)
        self.assertAlmostEqual(result.offset, -71)
        self.assertAlmostEqual(result.before, 0)
        self.assertFalse(result.filters)
        for kwargs in ({"rig": "B&K 5128"}, {"convention": "raw"}, {"form": "in-ear"}):
            with self.assertRaises(ValueError):
                fit_eq(replace(target, **kwargs), target)

    def test_filters_at_supported_rates(self):
        for rate in (8_000, 44_100, 48_000, 96_000, 192_000, 384_000):
            bands = tuple(Filter(f, q, gain, kind) for f, q, gain, kind in (
                (20, 6, -12, "bell"), (80, 0.7, 6, "low_shelf"),
                (0.3 * min(rate, 48_000), 0.7, -6, "high_shelf")))
            sos = compile_sos(bands, rate)
            for row in sos:
                self.assertLess(np.max(abs(np.roots(row[3:]))), 1)
            self.assertTrue(np.isfinite(sosfilt(sos, np.r_[1., np.zeros(8191)])).all())
            gain = response_db(sos, np.geomspace(5, rate / 2, 8192), rate)
            self.assertLess(float(np.max(gain)) + safe_preamp(sos, rate), -0.99)
            np.testing.assert_allclose(response_db(sos[1:2], np.array([0., rate / 2]), rate), [6, 0], atol=1e-7)
            np.testing.assert_allclose(response_db(sos[2:], np.array([0., rate / 2]), rate), [0, -6], atol=1e-7)

    def test_curve_and_preset_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "test.csv")
            path.write_text("frequency,raw,target\n200,70,1\n350,71,2\n500,71,2\n700,70,1\n")
            curve = read_curve(path, rig="test", convention="raw", form="over-ear",
                               source="fixture", license="synthetic", column="raw")
            db = Library(Path(folder, "profiles.sqlite3"))
            key = db.save_curve(curve)
            np.testing.assert_array_equal(db.curves()[key].db, curve.db)
            preset = Preset("Example", (Filter(400, 1, -2),), model="Sony WH-1000XM4")
            db.save_preset("a", preset)
            self.assertEqual(db.preset("a"), preset)
            self.assertIsNone(db.preset("b"))
            db.forget_preset("a")
            self.assertIsNone(db.preset("a"))
            self.assertEqual(model_candidates("Headphones (WH-1000XM4C)"), ("Sony WH-1000XM4C",))

    def test_portable_peq_text(self):
        preset = Preset.from_peq("Preamp: -5.5 dB\nFilter 1: ON PK Fc 350 Hz Gain -4 dB Q 1.2\n"
                                 "Filter 2: ON LS Fc 75 Hz Gain 3.5 dB Q 0.70\n", "AutoEq example")
        self.assertEqual(len(preset.filters), 2)
        recreated = Preset.from_peq(preset.text(), "export")
        for p in (preset, recreated):
            self.assertLessEqual(p.pipeline(48000)[1], -5.5)
        with self.assertRaises(ValueError):
            Preset.from_peq("Filter 1: ON PK Fc 800 Hz Gain 12 dB Q 1", "unsafe")


if __name__ == "__main__":
    unittest.main()
