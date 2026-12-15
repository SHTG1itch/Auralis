"""Auralis Windows desktop application."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from math import log10
from pathlib import Path
import re
import sys

from PySide6.QtCore import QStandardPaths, Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFileDialog, QFrame,
                               QHBoxLayout, QMainWindow, QMessageBox, QProgressBar,
                               QScrollArea, QSlider, QStackedWidget, QVBoxLayout, QWidget)

from . import __version__
from .audio import AudioError, EndpointWatch, Player, Source, enumerate_endpoints
from .profiles import Library, Preset, model_candidates
from .widgets import STYLE, button, card, field, form, label, row


class Auralis(QMainWindow):
    finished = Signal(int, object, str)

    def __init__(self, database=None):
        super().__init__()
        self.setWindowTitle("Auralis")
        self.setMinimumSize(880, 660)
        self.resize(1150, 820)
        location = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        self.db = Library(database or location / "library.sqlite3")
        self.location = database.parent if database else location
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Auralis analysis")
        self.jobs = {}
        self.next_job = 0
        self.finished.connect(self.complete_job)
        self.events = deque(maxlen=40)
        self.player = self.queued = self.watch = None
        self.active_source = None
        self.awaiting_route = False
        self.track: Path | None = None
        self.endpoint = None
        self.endpoints = []
        self.preset = Preset()
        self.route_choice = ""
        self.session_bypass = None
        self.refresh_tick = 0
        self.last_metrics = None
        self.volume_db = -18
        self.closing = False
        self._build()
        try:
            self.watch = EndpointWatch()
            self.refresh_endpoints()
        except AudioError as error:
            self.notify(str(error))
        self.timer = QTimer(self, timeout=self.tick)
        self.timer.start(140)

    def page(self, title, intro):
        view = QScrollArea()
        view.setWidgetResizable(True)
        frame = QWidget(objectName="workspace")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(27, 18, 27, 26)
        lay.setSpacing(15)
        lay.addWidget(label(title, "title"))
        if intro:
            lay.addWidget(label(intro, "hint", True))
        view.setWidget(frame)
        self.pages.addWidget(view)
        return lay

    def _build(self):
        root = QWidget(objectName="workspace")
        vertical = QVBoxLayout(root)
        vertical.setContentsMargins(0, 0, 0, 0)
        vertical.setSpacing(0)
        main = QHBoxLayout()
        main.setSpacing(0)
        sidebar = QFrame(objectName="sidebar")
        sidebar.setFixedWidth(197)
        menu = QVBoxLayout(sidebar)
        menu.setContentsMargins(15, 21, 15, 20)
        menu.setSpacing(8)
        mark = label("A", "brandMark")
        mark.setFixedSize(31, 31)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand = row(mark, label("Auralis", "brand"))
        brand.addStretch()
        menu.addLayout(brand)
        menu.addSpacing(27)
        self.pages = QStackedWidget()
        group = QButtonGroup(self)
        titles = ("Overview", "Devices", "Equalizer", "Resonance", "Preferences", "Listening context", "Diagnostics")
        for index, name in enumerate(titles):
            link = button(name, lambda checked=False, i=index: self.navigate(i), "navigation")
            link.setCheckable(True)
            group.addButton(link, index)
            menu.addWidget(link)
        group.button(0).setChecked(True)
        self.menu = group
        menu.addStretch()
        menu.addWidget(label("Offline · Windows audio", "hint"))
        main.addWidget(sidebar)
        main.addWidget(self.pages, 1)
        vertical.addLayout(main, 1)

        transport, transport_layout = card()
        transport.setObjectName("transport")
        transport_layout.setContentsMargins(16, 8, 16, 8)
        self.source_label = label("No audio selected", "hint")
        self.source_label.setMinimumWidth(135)
        self.source_label.setMaximumWidth(230)
        self.bypass = button("Bypass on", self.click_bypass, "toggle")
        self.bypass.setCheckable(True)
        self.bypass.setChecked(True)
        self.level = QSlider(Qt.Orientation.Horizontal)
        self.level.setAccessibleName("Playback volume in decibels")
        self.level.setRange(-60, 0)
        self.level.setValue(self.volume_db)
        self.level.setMaximumWidth(135)
        self.level.valueChanged.connect(self.update_intent)
        self.volume_label = label("−18 dB", "hint")
        self.volume_label.setMinimumWidth(49)
        transport_layout.addLayout(row(button("Open audio…", self.open_track), button("Play", self.play_track, "primary"),
                                       button("Stop", self.stop_audio), self.source_label, self.bypass,
                                       label("Volume", "hint"), self.level, self.volume_label))
        self.status = label("Starting…", "hint", True)
        transport_layout.addWidget(self.status)
        vertical.addWidget(transport)
        self.setCentralWidget(root)
        self._overview()
        self._devices()
        from .equalizer_ui import EqualizerPage
        from .resonance_ui import ResonancePage
        from .preference_ui import PreferencePage
        self.eq = EqualizerPage(self)
        self.room = ResonancePage(self)
        self.preferences = PreferencePage(self)
        self._context()
        self._diagnostics()

    def _overview(self):
        lay = self.page("Overview", "Windows audio calibration for headphones and rooms.")
        strip = QHBoxLayout()
        for title, name, initial in (
            ("Endpoint sample rate", "home_rate", "—"), ("Peak meter", "home_peak", "—"),
            ("Preset", "home_preset", "Bypass"),
        ):
            widget, inside = card(title)
            value = label(initial, "value", True)
            setattr(self, name, value)
            inside.addWidget(value)
            strip.addWidget(widget, 1)
        lay.addLayout(strip)
        widget, inside = card("Output route")
        self.home_route = label("Finding Windows endpoints…", "route", True)
        self.home_confidence = label("No device profile selected", "hint", True)
        self.meter = QProgressBar()
        self.meter.setRange(0, 1000)
        self.meter.setTextVisible(False)
        inside.addWidget(self.home_route)
        inside.addWidget(self.home_confidence)
        inside.addWidget(self.meter)
        inside.addLayout(row(button("Select output", lambda: self.navigate(1)),
                             button("Open equalizer", lambda: self.navigate(2), "primary")))
        lay.addWidget(widget)

        widget, inside = card("Try a workflow")
        inside.addWidget(label("Explore a simulated response, inspect your room modes, or compare two blind tone settings.", "hint", True))
        inside.addLayout(row(button("Headphone demo", self.open_demo), button("Room lab", lambda: self.navigate(3)),
                             button("Start a listening trial", lambda: self.navigate(4))))
        lay.addWidget(widget)
        lay.addStretch()

    def _devices(self):
        lay = self.page("Devices", "Choose a Windows output and confirm the headphones or speakers attached to it.")
        widget, inside = card("Windows output")
        fields = form(inside)
        self.output_choice = QComboBox()
        self.output_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.output_choice.activated.connect(self.select_device)
        fields.addRow("Output", self.output_choice)
        self.device_details = label("Waiting for endpoint information", "hint", True)
        inside.addWidget(self.device_details)
        inside.addWidget(button("Refresh devices", self.refresh_endpoints))
        lay.addWidget(widget)

        widget, inside = card("Headphone or speaker identity")
        fields = form(inside)
        self.model = field(fields, "Confirmed model")
        self.model.setPlaceholderText("Manufacturer and model")
        self.mode = field(fields, "Connection / settings")
        self.mode.setPlaceholderText("Example: Bluetooth, ANC on, vendor EQ off, firmware 2.5")
        self.candidate_hint = label("Select an endpoint to see possible name matches.", "hint", True)
        inside.addWidget(self.candidate_hint)
        inside.addLayout(row(button("Confirm identity", self.save_identity, "primary"),
                             button("Review matching reference", lambda: self.eq.confirm_catalog()),
                             button("Forget mapping and preset", self.forget_identity)))
        lay.addWidget(widget)

        widget, inside = card("Virtual audio cable")
        fields = form(inside)
        self.virtual_input = QComboBox()
        fields.addRow("Installed virtual input", self.virtual_input)
        inside.addWidget(label("Set your source app to the cable's playback endpoint and select a different physical output above. Use a source you have permission to route. Windows and Bluetooth buffering add latency.", "hint", True))
        inside.addWidget(button("Start virtual route", self.start_virtual))
        lay.addWidget(widget)
        lay.addStretch()

    def _diagnostics(self):
        lay = self.page("Diagnostics", "Audio stream health and local session events.")
        widget, inside = card("Stream")
        self.diag = label("Idle", "hint", True)
        self.diag.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inside.addWidget(self.diag)
        inside.addWidget(label(f"Auralis {__version__} · RBJ SOS revision 1 · native WASAPI stereo float", "hint", True))
        lay.addWidget(widget)
        widget, inside = card("Recent events")
        self.log = label("No events yet", "hint", True)
        self.log.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inside.addWidget(self.log)
        lay.addWidget(widget)
        lay.addStretch()

    def _context(self):
        lay = self.page("Listening context", "Set your own labels for listening sessions. Preferences are learned from blind choices within a label.")
        widget, inside = card("Personal listening notes")
        self.contexts = QComboBox()
        fields = form(inside)
        fields.addRow("Saved labels", self.contexts)
        self.context_name = field(fields, "Label", "Everyday")
        self.notes = field(fields, "Favorites or notes")
        self.notes.setPlaceholderText("Artists, moods, or sound profiles you choose")
        inside.addWidget(button("Save listening context", self.save_context, "primary"))
        self.contexts.activated.connect(self.load_context)
        self.contexts.addItems(self.db.contexts())
        lay.addWidget(widget)
        widget, inside = card("Online accounts")
        inside.addWidget(label("Spotify connection is disabled. Listening notes and trial results are stored locally.", "hint", True))
        lay.addWidget(widget)
        lay.addStretch()

    def save_context(self):
        name = self.context_name.text().strip()
        if not name:
            return self.notify("Enter a listening label")
        self.db.save_context(name, self.notes.text())
        self.contexts.clear()
        self.contexts.addItems(self.db.contexts())
        self.contexts.setCurrentText(name)
        self.preferences.reload_contexts(name)
        self.notify(f"Saved listening context {name}")

    def load_context(self):
        current = self.contexts.currentText()
        self.context_name.setText(current)
        self.notes.setText(self.db.contexts().get(current, ""))

    def notify(self, message, log=True):
        self.status.setText(message)
        if log:
            self.events.appendleft(f"{datetime.now():%H:%M:%S}  {message}")
            self.log.setText("\n".join(self.events))

    def navigate(self, index):
        self.menu.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)

    def open_demo(self):
        self.navigate(2)
        self.eq.demo()

    def submit(self, operation, success, failure=None):
        self.next_job += 1
        key = self.next_job
        self.jobs[key] = (success, failure)
        future = self.pool.submit(operation)

        def publish(result):
            if self.closing:
                return
            try:
                value = result.result()
            except Exception as error:
                self.finished.emit(key, None, str(error))
            else:
                self.finished.emit(key, value, "")

        future.add_done_callback(publish)

    def complete_job(self, key, result, error):
        success, failure = self.jobs.pop(key)
        if error:
            if failure:
                failure(error)
            else:
                self.notify(error)
        else:
            success(result)

    def refresh_endpoints(self):
        try:
            self.endpoints = enumerate_endpoints()
        except AudioError as error:
            self.notify(str(error))
            return
        outputs = [e for e in self.endpoints if not e.capture]
        self.output_choice.clear()
        self.output_choice.addItem("Follow Windows multimedia default", "")
        for endpoint in outputs:
            self.output_choice.addItem(endpoint.description, endpoint.id)
        if self.route_choice:
            index = self.output_choice.findData(self.route_choice)
            if index < 0:
                self.output_choice.addItem("Selected endpoint is disconnected", self.route_choice)
                index = self.output_choice.count() - 1
            self.output_choice.setCurrentIndex(index)
        old_capture = self.virtual_input.currentData()
        self.virtual_input.clear()
        for endpoint in self.endpoints:
            if endpoint.capture and self.is_virtual(endpoint):
                self.virtual_input.addItem(endpoint.description, endpoint.id)
        if old_capture:
            self.virtual_input.setCurrentIndex(max(0, self.virtual_input.findData(old_capture)))
        self.room.refresh_inputs(self.endpoints)
        incoming = next((e for e in outputs if e.id == self.route_choice), None) if self.route_choice else next(
            (e for e in outputs if e.roles & 2), next((e for e in outputs if e.roles & 1), None))
        self.resolve_device(incoming)

    @staticmethod
    def is_virtual(endpoint):
        return endpoint.transport == "Virtual" or bool(re.search(r"vb-audio|virtual (audio|cable)|blackhole|voicemeeter", endpoint.label, re.I))

    def select_device(self):
        self.route_choice = self.output_choice.currentData() or ""
        self.refresh_endpoints()

    def resolve_device(self, incoming):
        changed = (incoming.id if incoming else None) != (self.endpoint.id if self.endpoint else None)
        self.endpoint = incoming
        if changed:
            if self.player or self.queued:
                old = self.player
                # Preserve playback position for local files. Live capture and listening trials require a deliberate restart.
                if old and old.source.path:
                    self.active_source = replace(old.source, frame=old.source.frame + int(old.metrics.frames))
                elif not (self.active_source and self.active_source.path):
                    self.active_source = None
                self.stop_audio(clear_source=False)
            self.awaiting_route = bool(not incoming and self.active_source and self.active_source.path)
            try:
                self.preset = (self.db.preset(incoming.id) if incoming else None) or Preset()
            except (ValueError, TypeError, KeyError):
                self.preset = Preset()
                self.notify("Saved preset is invalid. The route will start in bypass.")
            correction = incoming and (self.preset.filters or self.preset.preference_filters
                                       or self.preset.spatial or any(self.preset.delay_ms))
            self.bypass.setChecked(not correction or bool(self.session_bypass))
            self.eq.set_preset(self.preset)
            self.preferences.route_changed()
            self.model.setText(self.preset.model)
            self.mode.setText(self.preset.mode if self.preset.model else "")
            if incoming and self.active_source and not self.room.recording:
                self.start_audio(self.active_source)
            self.notify("Selected " + incoming.label if incoming else "Output disconnected. Audio paused.")
        self.bypass.setText("Bypass on" if self.bypass.isChecked() else "EQ on")
        self.repaint_route()

    def repaint_route(self):
        endpoint = self.endpoint
        self.home_route.setText(endpoint.description if endpoint else "No Windows output")
        self.home_rate.setText(f"{endpoint.rate / 1000:g} kHz" if endpoint and endpoint.rate else "—")
        self.home_preset.setText("Bypass" if self.bypass.isChecked() else self.preset.name)
        candidates = model_candidates(endpoint.label) if endpoint else ()
        self.candidate_hint.setText("Confirm the actual model before applying a measurement. " + (
            f"Name candidate: {' / '.join(candidates)}" if candidates else "An analog jack or DAC can hide the attached headphone model."))
        if not self.model.text() and len(candidates) == 1:
            self.model.setPlaceholderText(candidates[0])
        if endpoint:
            roles = ", ".join(name for i, name in enumerate(("Console", "Multimedia", "Communications")) if endpoint.roles & (1 << i))
            self.device_details.setText(f"{endpoint.description} · {endpoint.channels} channels\nDefault roles: {roles or 'None'}\n"
                                        f"Endpoint: {endpoint.id}\nContainer: {endpoint.container or 'Unavailable'}"
                                        + (f"\nPnP: {endpoint.instance}" if endpoint.instance else "")
                                        + ("\nBluetooth buffering varies. A headset microphone can switch Windows to a lower-quality profile."
                                           if endpoint.transport == "Bluetooth" else ""))
        else:
            self.device_details.setText("No active output endpoint.")
        confidence = "Identity confirmed · mode documented" if self.preset.model and self.preset.mode != "Unknown" else (
            "Identity confirmed · settings unknown" if self.preset.model else ("Unconfirmed name match" if candidates else "Unknown headphone or speaker"))
        self.home_confidence.setText(confidence + (f" · {self.preset.reference}" if self.preset.reference else ""))

    def save_identity(self):
        if not self.endpoint or not self.model.text().strip():
            return self.notify("Select an output and type the verified model name")
        model = self.model.text().strip()
        mode = self.mode.text().strip() or "Unknown"
        current = self.preset if (self.preset.model, self.preset.mode) == (model, mode) else Preset()
        self.install_preset(replace(current, model=model, mode=mode), activate=not self.bypass.isChecked())
        self.notify(f"Confirmed {model} · {mode}")

    def forget_identity(self):
        if not self.endpoint:
            return
        self.db.forget_preset(self.endpoint.id)
        self.preset = Preset()
        self.bypass.setChecked(True)
        self.model.clear()
        self.mode.clear()
        self.eq.set_preset(self.preset)
        self.update_intent()
        self.notify("Removed this endpoint's saved mapping and preset")

    def install_preset(self, preset, activate=True, refresh_editor=True):
        if not self.endpoint:
            self.notify("Select a Windows output first")
            return False
        try:
            if self.player and self.active_source:
                preset.pipeline(self.player.rate)
            self.db.save_preset(self.endpoint.id, preset)
        except (ValueError, TypeError) as error:
            self.notify(str(error))
            return False
        self.preset = preset
        self.bypass.setChecked(not activate or not (preset.filters or preset.preference_filters
                                                  or preset.spatial or any(preset.delay_ms)))
        self.session_bypass = not activate
        if refresh_editor:
            self.eq.set_preset(preset)
        self.update_intent()
        return True

    def open_track(self):
        filename, _ = QFileDialog.getOpenFileName(self, "Select local audio", "", "WAV and FLAC (*.wav *.flac)")
        if filename:
            self.track = Path(filename)
            self.source_label.setText(self.source_label.fontMetrics().elidedText(self.track.name, Qt.TextElideMode.ElideRight, 210))
            self.source_label.setToolTip(self.track.name)
            self.notify("Local audio ready")

    def play_track(self):
        if not self.track:
            self.open_track()
        if self.track:
            self.start_audio(Source(path=self.track))

    def start_audio(self, source, neutral=False):
        if not self.endpoint:
            self.notify("Connect or select a Windows output")
            return False
        if self.room.recording:
            self.notify("Stop the room measurement before starting playback")
            return False
        if source.capture and self.is_virtual(self.endpoint):
            self.notify("Choose a physical output to prevent a virtual cable feedback loop")
            return False
        self.active_source = source
        self.awaiting_route = False
        self.queued = (self.endpoint.id, source, neutral)
        if self.player:
            self.player.close()
        else:
            self.play_queued()
        return True

    def play_queued(self):
        if not self.queued:
            return
        endpoint, source, neutral = self.queued
        self.queued = None
        self.audio_neutral = neutral
        self.player = Player(endpoint, source, self.preset, self.volume_db, neutral or self.bypass.isChecked())
        self.notify("Resolving Windows audio route…", log=False)

    def start_virtual(self):
        capture = self.virtual_input.currentData()
        if not capture:
            return self.notify("No supported virtual capture endpoint is installed")
        confirmed = QMessageBox.question(self, "Start permitted virtual playback",
            "Start routing the selected virtual cable to your physical output? Check your source app is assigned to the cable.")
        if confirmed == QMessageBox.StandardButton.Yes:
            self.start_audio(Source(capture=capture))

    def stop_audio(self, clear_source=True):
        self.queued = None
        if clear_source:
            self.active_source = None
            self.awaiting_route = False
        if self.player:
            self.player.close()

    def update_intent(self, *_):
        bypass = self.bypass.isChecked()
        self.bypass.setText("Bypass on" if bypass else "EQ on")
        self.volume_db = self.level.value()
        self.volume_label.setText(f"{self.volume_db} dB")
        if self.player:
            self.player.intent = (self.preset, self.volume_db, bypass or self.audio_neutral)
        self.repaint_route()

    def click_bypass(self):
        self.session_bypass = self.bypass.isChecked()
        self.update_intent()

    def tick(self):
        self.refresh_tick += 1
        if self.watch and (self.watch.handle or self.refresh_tick % 30 == 0) and self.watch.changed():
            self.refresh_endpoints()
        player = self.player
        if player and not player.thread.is_alive():
            self.last_metrics = (player.rate, player.metrics, player.state)
            self.player = None
            if player.error:
                if player.source.path and self.active_source:
                    self.active_source = replace(player.source, frame=player.source.frame + int(player.metrics.frames))
                self.notify(player.error)
                self.refresh_endpoints()
            elif not self.queued and not self.awaiting_route:
                self.active_source = None
                self.notify("Playback stopped", log=False)
            self.play_queued()
        player = self.player
        if player:
            self.last_metrics = (player.rate, player.metrics, player.state)
            if player.state == "Running" and self.status.text() == "Resolving Windows audio route…":
                self.notify("Playing on the selected output", log=False)
        if self.last_metrics:
            rate, stats, state = self.last_metrics
            peak_db = 20 * log10(max(stats.peak, 0.000001))
            self.meter.setValue(max(0, round((peak_db + 60) * 1000 / 60)) if player else 0)
            self.home_peak.setText(f"{peak_db:.1f} dBFS" if player else "—")
            cpu = 100 * stats.total_us * rate / max(1, 1_000_000 * stats.frames)
            self.diag.setText(f"{state} · {rate:,} Hz stream · {stats.latency_ms:.1f} ms reported WASAPI latency\n"
                              f"Pull processing p50 ≤ {stats.percentile_us(.50)} µs, p95 ≤ {stats.percentile_us(.95)} µs, max {stats.max_us} µs\n"
                              f"Render work / delivered audio {cpu:.2f}% · {stats.queued} queued frames · {stats.frames:,} delivered frames\n"
                              f"Underruns {stats.underruns} · limiter frames {stats.clipped}")

    def closeEvent(self, event):
        self.closing = True
        self.stop_audio()
        self.room.cancel()
        if self.watch:
            self.watch.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        if self.player:
            self.player.thread.join(timeout=0.6)
        super().closeEvent(event)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Auralis")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Auralis()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
