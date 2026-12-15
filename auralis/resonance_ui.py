"""Room geometry and explicit microphone measurement workflow."""

from dataclasses import replace
from pathlib import Path
import csv
import threading

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal, QObject
from PySide6.QtWidgets import QComboBox, QFileDialog, QListWidget, QListWidgetItem, QMessageBox, QVBoxLayout, QWidget
import soundfile as sf

from .audio import Source, record_sweep
from .curves import read_curve
from .equalizer_ui import spin
from .profiles import Preset
from .resonance import Room, alignment_delays, analyze_impulse, deconvolve, optimize_placement, room_eq, sweep
from .widgets import BLUE, GOLD, MINT, Plot, RoomMap, button, card, choose, field, form, label, row


def triplet(text, count=3):
    values = tuple(float(part.strip()) for part in text.split(","))
    if len(values) != count or not all(np.isfinite(values)):
        raise ValueError(f"Enter {count} numbers separated by commas")
    return values


class ResonancePage(QObject):
    status = Signal(str)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.stop = None
        self.measurement = None
        self.displayed_curve = None
        self.model = None
        self.candidate = None
        self.calculated = None
        self.result_endpoint = None
        self.result_inputs = None
        self.level_checked = None
        self.geometry_version = 0
        self.status.connect(self.progress)
        lay = host.page("Resonance", "Model a rectangular room, measure speakers and check correction across listening positions.")

        widget, inside = card("Room geometry")
        controls = QWidget()
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        fields = form(controls_layout)
        self.units = choose(fields, "Coordinate units", ("Meters", "Feet"))
        self.dims = field(fields, "Width, depth, height", "5.2, 3.8, 2.55")
        self.left = field(fields, "Left speaker (x, y, z)", "1.5, 0.75, 1.0")
        self.right = field(fields, "Right speaker (x, y, z)", "3.7, 0.75, 1.0")
        self.ears = field(fields, "Seats (separate with |)", "2.6, 2.6, 1.15 | 2.1, 2.6, 1.15 | 3.1, 2.6, 1.15")
        self.furniture = field(fields, "Furniture zones")
        self.furniture.setPlaceholderText("x0, y0, x1, y1 | …")
        self.absorption = field(fields, "Surface absorption", "0.16, 0.16, 0.20, 0.20, 0.30, 0.12")
        self.absorption.setToolTip("Order: x−, x+, y−, y+, floor, ceiling")
        self.temperature = spin(fields, "Temperature (°C)", -10, 50, 1, 20)
        self.toe = spin(fields, "Left toe-in (degrees)", -90, 90, 5, 12)
        self.clearance = spin(fields, "Clearance from walls (m)", 0.1, 2, 0.1, 0.35)
        self.shift = spin(fields, "Maximum seat shift (m)", 0, 2, 0.1, 0.65)
        self.mode_choice = QComboBox()
        self.mode_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.mode_choice.setMinimumContentsLength(16)
        self.mode_choice.currentIndexChanged.connect(self.update_map)
        fields.addRow("Room mode", self.mode_choice)
        self.map = RoomMap()
        preview = QWidget()
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(self.map)
        self.model_info = label("", "hint", True)
        preview_layout.addWidget(self.model_info)
        preview_layout.addStretch()
        columns = row(controls, preview)
        columns.setSpacing(17)
        columns.setStretch(0, 5)
        columns.setStretch(1, 4)
        inside.addLayout(columns)
        self.optimize_button = button("Compare placements", self.optimize)
        inside.addLayout(row(button("Update room model", self.save_model, "primary"), self.optimize_button))
        self.placement = label("", "route", True)
        inside.addWidget(self.placement)
        lay.addWidget(widget)

        widget, inside = card("Sweep and impulse response")
        fields = form(inside)
        self.input = QComboBox()
        fields.addRow("Measurement microphone", self.input)
        self.input.currentIndexChanged.connect(self.reset_level)
        self.channel = choose(fields, "Speaker under test", ("Left", "Right"))
        self.mic_channel = choose(fields, "Recorded channel", ("Left / mono", "Right"))
        self.mic_type = choose(fields, "Microphone", ("Uncalibrated / unknown", "Measurement USB mic"))
        self.sweep_level = spin(fields, "Sweep level (dBFS)", -55, -18, 1, -32)
        self.channel.currentIndexChanged.connect(self.reset_level)
        self.sweep_level.valueChanged.connect(self.reset_level)
        self.seat = field(fields, "Measurement label", "Seat 1")
        self.measure = button("Record sweep…", self.start_measurement, "primary")
        self.stop_button = button("Stop measurement", self.cancel)
        self.stop_button.setEnabled(False)
        inside.addLayout(row(button("Play level test", self.level_test), self.measure, self.stop_button))
        inside.addLayout(row(button("Import impulse WAV…", self.import_impulse), button("Import REW response…", self.import_rew),
                             button("Save derived response", self.save_measurement),
                             button("Export CSV…", self.export_response)))
        self.measurement_info = label("Record with a measurement mic or import a room response. Keep Windows mic enhancements and automatic gain control off where possible. Levels are relative.", "hint", True)
        inside.addWidget(self.measurement_info)
        self.measurement_view = QComboBox()
        self.measurement_view.addItems(("Frequency response", "Impulse response", "Energy decay"))
        self.measurement_view.currentIndexChanged.connect(self.render_measurement)
        inside.addWidget(self.measurement_view)
        self.measurement_plot = Plot()
        inside.addWidget(self.measurement_plot)
        lay.addWidget(widget)

        widget, inside = card("Multi-seat room EQ")
        self.library = QListWidget()
        self.library.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.library.setMaximumHeight(145)
        inside.addWidget(self.library)
        fields = form(inside)
        self.tilt = spin(fields, "House curve (dB/octave)", -3, 1, 0.25, -1)
        self.crossover = spin(fields, "Optional high-pass (Hz; 0 disables)", 0, 200, 5, 0)
        self.arrivals = field(fields, "Referenced left, right arrival (ms)")
        self.arrivals.setPlaceholderText("Optional · same timing reference required")
        self.eq_button = button("Fit room EQ", self.fit_room)
        inside.addWidget(label("Select responses from different seats for the same playback setup. Remeasure after applying and compare the new response with the prediction.", "hint", True))
        inside.addLayout(row(self.eq_button, button("Apply room preset", self.apply, "primary"),
                             button("Remove selected responses…", self.remove_measurements)))
        self.eq_plot = Plot()
        inside.addWidget(self.eq_plot)
        self.eq_info = label("", "hint", True)
        inside.addWidget(self.eq_info)
        lay.addWidget(widget)
        lay.addStretch()
        self.units.currentIndexChanged.connect(self.convert_units)
        settings = host.db.setting("room") or {}
        if settings:
            self.units.blockSignals(True)
            self.units.setCurrentIndex(settings["units"])
            self.units.blockSignals(False)
            for name in ("dims", "left", "right", "ears", "absorption"):
                getattr(self, name).setText(settings[name])
            self.furniture.setText(settings.get("furniture", ""))
            for name in ("temperature", "toe", "clearance", "shift"):
                getattr(self, name).setValue(settings[name])
        self.refresh_model()
        self.reload_library()

    @property
    def recording(self):
        return self.stop is not None

    def progress(self, message):
        self.measurement_info.setText(message)

    def convert_units(self, index):
        scale = 1 / 0.3048 if index == 1 else 0.3048
        for field_ in (self.dims, self.left, self.right, self.ears, self.furniture):
            try:
                count = 4 if field_ is self.furniture else 3
                points = [triplet(group, count) for group in field_.text().split("|") if group.strip()]
            except ValueError:
                continue
            field_.setText(" | ".join(", ".join(f"{point * scale:.5g}" for point in group) for group in points))
        self.refresh_model()

    def geometry(self):
        scale = 0.3048 if self.units.currentIndex() else 1.0

        def point(text):
            return tuple(scale * value for value in triplet(text))

        room = Room(point(self.dims.text()), self.temperature.value(), triplet(self.absorption.text(), 6))
        left, right = point(self.left.text()), point(self.right.text())
        seats = [point(text) for text in self.ears.text().split("|") if text.strip()]
        if not 1 <= len(seats) <= 12:
            raise ValueError("Enter one to twelve listening positions")
        for position in (left, right, *seats):
            room.validate_point(position)
        return room, left, right, seats

    def furniture_zones(self, room):
        scale = 0.3048 if self.units.currentIndex() else 1.0
        zones = [tuple(scale * number for number in triplet(text, 4))
                 for text in self.furniture.text().split("|") if text.strip()]
        width, depth, _ = room.dimensions
        if len(zones) > 12 or any(not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= depth)
                              for x0, y0, x1, y1 in zones):
            raise ValueError("Furniture zones need ordered x0, y0, x1, y1 coordinates inside the room")
        return zones

    def refresh_model(self):
        try:
            room, left, right, seats = self.geometry()
            self.model = room, left, right, seats, self.furniture_zones(room)
        except ValueError as error:
            return self.host.notify(str(error))
        self.geometry_version += 1
        self.candidate = None
        self.placement.clear()
        self.mode_choice.blockSignals(True)
        self.mode_choice.clear()
        self.mode_choice.addItem("No pressure overlay", None)
        modes = room.modes()
        for mode in modes:
            i, j, k = mode.order
            self.mode_choice.addItem(f"{mode.frequency:.1f} Hz · {mode.kind} ({i}, {j}, {k})", mode)
        self.mode_choice.setCurrentIndex(1 if modes else 0)
        self.mode_choice.blockSignals(False)
        self.update_map()
        arrivals = room.reflections(left, seats[0], self.toe.value())
        rt = room.sabine()
        direct = arrivals[0][1]
        extras = " · ".join(f"{name} +{time - direct:.1f} ms" for name, time, gain in arrivals[1:4])
        rt_text = f"{rt:.2f} s" if rt is not None else "unavailable"
        self.model_info.setText(f"{len(modes)} rigid-wall modes below 250 Hz · {room.sound_speed:.1f} m/s\n"
                                f"Left speaker → seat 1: {direct:.1f} ms direct · {extras}\n"
                                f"Sabine estimate: {rt_text} · diffuse-field assumption, limited in small rooms")
        return True

    def save_model(self):
        if self.refresh_model():
            settings = {name: getattr(self, name).text() for name in ("dims", "left", "right", "ears", "absorption", "furniture")}
            settings.update({name: getattr(self, name).value() for name in ("temperature", "toe", "clearance", "shift")})
            settings["units"] = self.units.currentIndex()
            self.host.db.save_setting("room", settings)

    def update_map(self):
        if self.model:
            room, left, right, seats, zones = self.model
            self.map.set_scene(room, self.mode_choice.currentData(), left, right, seats, self.candidate, zones)

    def optimize(self):
        try:
            geometry = self.geometry()
        except ValueError as error:
            return self.host.notify(str(error))
        if not self.refresh_model():
            return
        zones = self.model[-1]
        version = self.geometry_version
        clearance, shift = self.clearance.value(), self.shift.value()
        self.optimize_button.setEnabled(False)
        self.placement.setText("Comparing feasible placements…")

        def completed(result):
            self.optimize_button.setEnabled(True)
            if version != self.geometry_version:
                return
            current, placements = result
            winner = placements[0]
            if winner.score >= current.score:
                self.placement.setText("Keep the current placement. No tested candidate improved this model.")
                return
            self.candidate = winner
            self.update_map()
            scale = 1 / 0.3048 if self.units.currentIndex() else 1

            def coordinates(values):
                return ", ".join(f"{value * scale:.2f}" for value in values)

            methods = " · ".join(f"{item.method} {item.score:.2f}" for item in placements)
            self.placement.setText(f"Model score {current.score:.2f} → {winner.score:.2f} · predicted seat variation {winner.seat_variation:.2f} dB\n"
                                   f"L ({coordinates(winner.left)}) · R ({coordinates(winner.right)}) · seat center ({coordinates(winner.listener)})\n"
                                   f"{methods}\nVerify with measurements. Geometry, absorption and furniture uncertainty affect predictions.")

        def failed(message):
            self.optimize_button.setEnabled(True)
            self.placement.setText(message)

        self.host.submit(lambda: optimize_placement(*geometry, clearance, shift, zones), completed, failed)

    def refresh_inputs(self, endpoints):
        selection = self.input.currentData()
        self.input.blockSignals(True)
        self.input.clear()
        for endpoint in endpoints:
            if endpoint.capture and not self.host.is_virtual(endpoint):
                self.input.addItem(endpoint.description, endpoint.id)
        index = self.input.findData(selection)
        if index >= 0:
            self.input.setCurrentIndex(index)
        self.input.blockSignals(False)

    def reset_level(self, *_):
        self.level_checked = None

    def measurement_settings(self):
        if not self.host.endpoint or self.host.is_virtual(self.host.endpoint):
            raise ValueError("Choose a physical speaker output")
        mic = self.input.currentData()
        if not mic:
            raise ValueError("Choose an installed measurement microphone")
        return self.host.endpoint.id, mic, self.channel.currentIndex(), self.sweep_level.value(), self.host.volume_db

    def level_test(self):
        try:
            settings = self.measurement_settings()
            rate = 48_000
            render = np.zeros((rate, 2), dtype=np.float32)
            render[:, settings[2]] = sweep(rate, 1, settings[3], 150, 1000)
        except ValueError as error:
            return self.host.notify(str(error))
        if self.host.start_audio(Source(samples=render, rate=rate), neutral=True):
            self.level_checked = settings
            self.progress("Confirm the test is audible at a comfortable level before starting a sweep.")

    def start_measurement(self):
        if self.recording:
            return
        try:
            settings = self.measurement_settings()
        except ValueError as error:
            return self.host.notify(str(error))
        if settings != self.level_checked:
            return self.host.notify("Play the level test on this route first")
        mic = self.mic_type.currentText()
        mic_channel = self.mic_channel.currentIndex()
        tag = self.seat.text().strip() or "Room"
        answer = QMessageBox.question(self.host, "Allow microphone capture",
            "Start the microphone and play the selected speaker sweep after a three-second countdown? Use Stop measurement to cancel.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.host.stop_audio()
        token = self.stop = threading.Event()
        self.measure.setEnabled(False)
        self.stop_button.setEnabled(True)

        def cleanup():
            self.stop = None
            self.measure.setEnabled(True)
            self.stop_button.setEnabled(False)

        def complete(result):
            cleanup()
            if token.is_set():
                self.progress("Measurement cancelled")
                return
            channel = "Left" if settings[2] == 0 else "Right"
            curve = replace(result.curve, name=f"{tag} · {channel}", source=f"Auralis sweep · {mic}")
            self.measurement = replace(result, curve=curve)
            self.render_measurement()
            self.host.notify("Room sweep analyzed. Save the derived response to keep it.")

        def failed(message):
            cleanup()
            self.progress(message)
            self.host.notify(message)

        def perform():
            rate = 48_000
            signal = sweep(rate, level_db=settings[3])
            render = np.zeros((len(signal), 2), dtype=np.float32)
            render[:, settings[2]] = signal
            recording = record_sweep(settings[0], settings[1], render, rate, token, self.status.emit, settings[4])
            return deconvolve(signal, recording[:, mic_channel], rate)

        def countdown(remaining):
            if token.is_set():
                cleanup()
                return self.progress("Measurement cancelled")
            if not self.host.endpoint or self.host.endpoint.id != settings[0]:
                cleanup()
                return self.progress("Output changed before the sweep")
            if remaining:
                self.progress(f"Starting sweep in {remaining}…")
                QTimer.singleShot(1000, lambda: countdown(remaining - 1))
            else:
                self.host.submit(perform, complete, failed)

        countdown(3)

    def cancel(self):
        if self.stop:
            self.stop.set()

    def import_impulse(self):
        filename, _ = QFileDialog.getOpenFileName(self.host, "Import time-domain impulse", "", "WAV (*.wav)")
        if not filename:
            return

        def load():
            with sf.SoundFile(filename) as audio:
                if len(audio) > 20 * audio.samplerate or audio.channels > 2:
                    raise ValueError("Use a mono or stereo impulse of at most 20 seconds")
                rate = audio.samplerate
                impulse = audio.read(dtype="float64", always_2d=True)
            result = analyze_impulse(impulse[:, 0], rate, f"Imported impulse · {Path(filename).name}")
            return replace(result, curve=replace(result.curve, name=Path(filename).stem))

        def completed(result):
            self.measurement = result
            self.render_measurement()

        self.host.submit(load, completed)

    def import_rew(self):
        filename, _ = QFileDialog.getOpenFileName(self.host, "Import REW text response", "", "REW response (*.txt *.csv)")
        if not filename:
            return

        def load():
            return read_curve(Path(filename), rig="Room relative", convention="relative", form="room",
                              source="Imported REW response", license="User measurement", mode="Speaker in room")

        def completed(curve):
            self.host.db.save_curve(curve)
            self.reload_library()
            self.measurement = None
            self.displayed_curve = curve
            self.measurement_view.setCurrentIndex(0)
            plot = self.measurement_plot
            plot.logarithmic, plot.y_unit = True, "dB"
            plot.show_series((curve.name, curve.frequency, curve.db, BLUE))
            self.progress(f"Imported {curve.name}. REW magnitude supplies no impulse or timing.")

        self.host.submit(load, completed)

    def render_measurement(self, *_):
        data = self.measurement
        if data is None:
            return
        self.displayed_curve = data.curve
        mode = self.measurement_view.currentIndex()
        plot = self.measurement_plot
        plot.logarithmic = mode == 0
        plot.y_unit = "amplitude" if mode == 1 else "dB"
        if mode == 1:
            stride = max(1, len(data.impulse) // 900)
            blocks = len(data.impulse) // stride
            envelope = data.impulse[:blocks * stride].reshape(blocks, stride)
            maximum = np.argmax(abs(envelope), axis=1)
            indexes = np.arange(blocks) * stride + maximum
            plot.show_series(("Impulse (ms)", indexes / data.rate * 1000, data.impulse[indexes], GOLD))
        elif mode == 2:
            response_size = min(len(data.impulse) - round(data.arrival_ms * data.rate / 1000), 3 * data.rate)
            ms = np.arange(len(data.decay_db)) * max(1, response_size // 1200) * 1000 / data.rate
            plot.show_series(("Schroeder decay (ms)", ms, np.maximum(data.decay_db, -80), BLUE))
        else:
            plot.show_series((data.curve.name, data.curve.frequency, data.curve.db, MINT))
        rt = f"{data.rt60:.2f} s" if data.rt60 is not None else "unavailable"
        modeled_rt = self.model[0].sabine() if self.model else None
        comparison = f" · Sabine model {modeled_rt:.2f} s" if modeled_rt else ""
        floor = f"{data.noise_dbfs:.1f} dBFS" if data.noise_dbfs is not None else "unavailable"
        self.progress(f"Arrival {data.arrival_ms:.2f} ms from capture start · noise {floor} · T20→RT60 {rt}{comparison}\n"
                      + "\n".join(data.warnings))

    def save_measurement(self):
        if self.measurement is None:
            return self.host.notify("Record or import an impulse first")
        if any("clipped" in warning for warning in self.measurement.warnings):
            return self.host.notify("Repeat the clipped measurement before saving it")
        self.host.db.save_curve(self.measurement.curve)
        self.reload_library()
        self.host.notify("Saved derived frequency response to the local library")

    def export_response(self):
        curve = self.displayed_curve
        if curve is None:
            return self.host.notify("Record or import a room response first")
        filename, _ = QFileDialog.getSaveFileName(self.host, "Export room response", "room-response.csv", "CSV (*.csv)")
        if not filename:
            return
        try:
            with Path(filename).open("w", encoding="utf-8", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(("frequency_hz", "spl_db"))
                writer.writerows(zip(curve.frequency, curve.db))
            self.host.notify("Exported the relative room response")
        except OSError as error:
            self.host.notify(str(error))

    def reload_library(self):
        self.library.clear()
        self.saved = self.host.db.curves("room")
        for key, curve in self.saved.items():
            item = QListWidgetItem(f"{curve.name} · {curve.source}")
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.library.addItem(item)

    def selected(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.library.selectedItems()]

    def remove_measurements(self):
        keys = self.selected()
        if not keys:
            return
        if QMessageBox.question(self.host, "Remove measurements", f"Delete {len(keys)} saved room response(s)?") == QMessageBox.StandardButton.Yes:
            for key in keys:
                self.host.db.remove_curve(key)
            self.reload_library()

    def fit_room(self):
        keys = self.selected()
        selection = [self.saved[key] for key in keys]
        if not selection:
            return self.host.notify("Select one or more room measurements")
        endpoint = self.host.endpoint
        rate = endpoint.rate if endpoint and endpoint.rate else 48_000
        tilt = self.tilt.value()
        self.eq_button.setEnabled(False)

        def completed(result):
            self.eq_button.setEnabled(True)
            self.calculated = result
            self.result_endpoint = endpoint.id if endpoint else None
            self.result_inputs = (frozenset(keys), tilt)
            f = result.frequency
            shading = (f, result.reference, result.uncertainty_db, GOLD) if result.uncertainty_db is not None else None
            self.eq_plot.show_series(("Seats", f, result.reference, GOLD), ("House curve", f, result.target, BLUE),
                                     ("Predicted", f, result.corrected, MINT), ribbon=shading)
            self.eq_info.setText(f"{len(selection)} response(s) · {result.before:.2f} → {result.after:.2f} dB RMS · {result.coverage:.0%} band coverage\n"
                                 + "\n".join(result.warnings))

        def failed(message):
            self.eq_button.setEnabled(True)
            self.host.notify(message)

        self.host.submit(lambda: room_eq(selection, tilt, rate), completed, failed)

    def apply(self):
        from .dsp import Filter

        if not self.calculated or not self.host.endpoint or self.host.endpoint.id != self.result_endpoint:
            return self.host.notify("Fit the room EQ for the selected output first")
        if self.result_inputs != (frozenset(self.selected()), self.tilt.value()):
            return self.host.notify("Refit with the current measurements and house curve first")
        result = self.calculated
        filters = result.filters
        crossover = self.crossover.value()
        if crossover:
            if crossover < 20:
                return self.host.notify("Set the high-pass to 20 Hz or above, or disable it")
            filters += (Filter(crossover, 2**-0.5, 0, "high_pass"),) * 2
        try:
            delays = alignment_delays(*triplet(self.arrivals.text(), 2)) if self.arrivals.text().strip() else (0, 0)
        except ValueError as error:
            return self.host.notify(str(error))
        preset = Preset("Room correction", filters, result.preamp, self.host.preset.mode,
                        self.host.preset.model, "Selected room responses", "Room house curve", delay_ms=delays)
        if self.host.install_preset(preset):
            self.host.notify("Room correction saved. Remeasure at the same seats to verify.")
