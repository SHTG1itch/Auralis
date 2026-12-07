"""Frozen application entry point and an offline packaging smoke check."""

from pathlib import Path
import sys

from auralis.desktop import Auralis, main


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--smoke":
        import tempfile

        from PySide6.QtWidgets import QApplication
        from auralis.audio import AudioError, enumerate_endpoints, library
        from auralis.catalog import bundled_catalog

        destination = Path(sys.argv[2])
        app = QApplication(["Auralis", "-platform", "offscreen"])
        with tempfile.TemporaryDirectory() as tmp:
            window = Auralis(Path(tmp) / "app.sqlite3")
            assert window.pages.count() == 7
            assert len(bundled_catalog()[0]) == 3
            library()
            try:
                endpoint_status = f"{len(enumerate_endpoints())} active endpoints"
            except AudioError:
                endpoint_status = "Windows endpoint service unavailable on this host"
            window.close()
            destination.write_text(f"7 pages, 3 licensed references, {endpoint_status}\n", encoding="utf-8")
    else:
        sys.exit(main())
