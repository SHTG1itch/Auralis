import unittest

import numpy as np
from scipy.signal import sosfilt

from auralis.audio import AdaptiveBridge, AudioError, configuration, library, process_preview
from auralis.dsp import Filter, compile_sos
from auralis.profiles import Preset


class AudioTest(unittest.TestCase):
    def test_rate_bridge_tracks_the_output_queue(self):
        inputs = np.tile(np.linspace(-0.5, 0.5, 700, dtype=np.float32)[:, None], (1, 2))
        high = AdaptiveBridge(1000)
        low = AdaptiveBridge(1000)
        above = below = 0
        for _ in range(85):
            surplus = high.convert(inputs, 2100)
            deficit = low.convert(inputs, 20)
            self.assertTrue(np.isfinite(surplus).all() and np.isfinite(deficit).all())
            above += len(surplus)
            below += len(deficit)
        self.assertLess(above, len(inputs) * 85)
        self.assertGreater(below, len(inputs) * 85)

    def test_native_impulse_stress_and_bypass(self):
        try:
            library()
        except AudioError as err:
            self.skipTest(str(err))
        rate = 48000
        rng = np.random.default_rng(48)
        bands = (Filter(58, 4, -9), Filter(770, 1.2, 6), Filter(4600, 0.7, -4, "high_shelf"))
        preset = Preset("comparison", bands)
        samples = np.zeros((2048, 2), dtype=np.float32)
        samples[0] = (0.5, -0.5)
        gain = float(configuration(preset, rate, 0).gain)
        output = process_preview(samples, preset, rate)
        expected = sosfilt(compile_sos(bands, rate), samples * gain, axis=0)
        np.testing.assert_allclose(output, expected, atol=2e-7)
        noisy = rng.uniform(-1, 1, (65536, 2)).astype(np.float32)
        bypass = process_preview(noisy, preset, rate, bypass=True)
        np.testing.assert_array_equal(bypass, noisy)
        for source in (noisy, np.sign(noisy), np.full_like(noisy, 1)):
            output = process_preview(source, preset, rate)
            self.assertTrue(np.isfinite(output).all())
            self.assertLessEqual(float(np.max(abs(output))), 0.999001)

    def test_native_stereo_delay(self):
        try:
            library()
        except AudioError as err:
            self.skipTest(str(err))
        impulse = np.zeros((600, 2), dtype=np.float32)
        impulse[0, :] = 0.5
        out = process_preview(impulse, Preset(delay_ms=(2, 5)), 48000)
        self.assertEqual((np.argmax(out[:, 0]), np.argmax(out[:, 1])), (96, 240))


if __name__ == "__main__":
    unittest.main()
