from pathlib import Path
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from auralis.audio import Endpoint
from auralis.desktop import Auralis


class DesktopTest(unittest.TestCase):
    def test_offline_confirmation_fit_preview_and_room_save(self):
        app = QApplication.instance() or QApplication(["Auralis test", "-platform", "offscreen"])
        with tempfile.TemporaryDirectory() as folder, patch("socket.socket.connect", side_effect=AssertionError("Network call")):
            db = Path(folder) / "library.sqlite3"
            window = Auralis(db)
            try:
                window.timer.stop()
                self.assertEqual(window.pages.count(), 7)
                endpoint = Endpoint()
                endpoint.id, endpoint.label, endpoint.rate = "fake-wired-dac", "Generic wired DAC", 48000
                window.resolve_device(endpoint)
                self.assertTrue(window.bypass.isChecked())
                window.open_demo()
                wait_for_jobs(app, window)
                self.assertIsNotNone(window.eq.fit)
                window.eq.apply()
                self.assertIn("Synthetic", window.status.text())
                self.assertIsNone(window.db.preset(endpoint.id))
                window.model.setText("Sennheiser HD 600")
                window.mode.setText("Wired, passive, stock pads")
                window.save_identity()
                window.eq.confirm_catalog()
                wait_for_jobs(app, window)
                self.assertIsNotNone(window.eq.fit)
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    window.eq.apply()
                record = window.db.preset(endpoint.id)
                self.assertEqual(record.model, "Sennheiser HD 600")
                self.assertEqual(len(record.source_sha256), 64)
                self.assertFalse(window.bypass.isChecked())
                window.click_bypass()
                window.room.furniture.setText("0.1, 0.1, 0.8, 0.5")
                window.room.save_model()
                self.assertEqual(window.db.setting("room")["furniture"], "0.1, 0.1, 0.8, 0.5")
                window.resolve_device(None)
                self.assertTrue(window.bypass.isChecked())
                window.resolve_device(endpoint)
                self.assertEqual(window.preset, record)
            finally:
                window.close()


def wait_for_jobs(app, window):
    end = monotonic() + 8
    while window.jobs and monotonic() < end:
        app.processEvents()
        sleep(0.01)
    if window.jobs:
        raise AssertionError("Desktop analysis worker did not complete")


if __name__ == "__main__":
    unittest.main()
