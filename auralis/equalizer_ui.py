"""Curve selection, fit preview and manual parametric editing."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QHeaderView, QMessageBox, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .calibration import demo_curves, fit_eq, rms
from .catalog import bundled_catalog, catalog_match
from .curves import Curve, read_curve
from .dsp import Filter, response_db
from .preferences import tone_target
from .profiles import Preset
from .widgets import BLUE, GOLD, MINT, PURPLE, Plot, button, card, choose, field, form, label, row


KINDS = ("bell", "low_shelf", "high_shelf", "low_pass", "high_pass")


def spin(parent, title, minimum, maximum, step, value):
    control = QDoubleSpinBox()
    control.setRange(minimum, maximum)
    control.setSingleStep(step)
    control.setValue(value)
    parent.addRow(title, control)
    return control


class EqualizerPage:
    def __init__(self, host):
        self.host = host
        self.fit = None
        self.fit_selection = None
        self.modified = host.preset
        self.serial = 0
        self.demo_reference, self.demo_target = demo_curves()
        self.catalog, self.catalog_targets = bundled_catalog()
        self.saved = {}
        lay = host.page("Equalizer", "Compare a reference response to a compatible target and preview a bounded correction.")

        widget, inside = card("Response")
        curves_column = QWidget()
        curves_controls = QVBoxLayout(curves_column)
        curves_controls.setContentsMargins(0, 0, 0, 0)
        fields = form(curves_controls)
        self.reference = QComboBox()
        self.target = QComboBox()
        for combo in (self.reference, self.target):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(15)
        fields.addRow("Reference", self.reference)
        fields.addRow("Target", self.target)
        fit_column = QWidget()
        fit_controls = QVBoxLayout(fit_column)
        fit_controls.setContentsMargins(0, 0, 0, 0)
        fields = form(fit_controls)
        self.tilt_low = spin(fields, "Bass preference (dB)", -4, 4, 0.5, 0)
        self.tilt_high = spin(fields, "Treble preference (dB)", -4, 4, 0.5, 0)
        self.count = QSpinBox()
        self.count.setRange(1, 10)
        self.count.setValue(6)
        fields.addRow("Fit filters", self.count)
        inside.addLayout(row(curves_column, fit_column))
        self.fit_button = button("Fit correction", self.analyze, "primary")
        inside.addLayout(row(button("Import curve…", self.import_curve), button("Custom target…", self.custom_target),
                             button("Demo", self.demo), self.fit_button))
        self.provenance = label("Select a measured curve and target or load the demo.", "hint", True)
        inside.addWidget(self.provenance)
        self.plot = Plot()
        inside.addWidget(self.plot)
        self.signed = QCheckBox("Show signed error (target − response)")
        self.signed.toggled.connect(self.redraw)
        inside.addWidget(self.signed)
        self.result = label("", "route", True)
        self.bands = label("", "hint", True)
        inside.addWidget(self.result)
        inside.addWidget(self.bands)
        lay.addWidget(widget)

        widget, inside = card("Parametric filters")
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(("Type", "Center (Hz)", "Q", "Gain (dB)"))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(120)
        self.table.setMaximumHeight(240)
        self.table.cellChanged.connect(self.redraw)
        inside.addWidget(self.table)
        fields = form(inside)
        self.preamp = spin(fields, "Requested preamp (dB)", -60, 0, 0.5, -3)
        self.spatial = spin(fields, "Stereo widening (%)", 0, 25, 2, 0)
        self.preamp.valueChanged.connect(self.redraw)
        self.spatial.valueChanged.connect(self.redraw)
        inside.addLayout(row(button("Add filter", self.add_filter), button("Remove row", self.remove_filter),
                             button("Reset filters", self.reset), button("Save and enable", self.apply, "primary")))
        inside.addLayout(row(button("Import preset…", self.import_preset), button("Export preset…", self.export_preset),
                             button("Remove saved curve…", self.remove_curve)))
        lay.addWidget(widget)
        lay.addStretch()
        self.reference.currentIndexChanged.connect(self.select_curves)
        self.target.currentIndexChanged.connect(self.select_curves)
        self.tilt_low.valueChanged.connect(self.clear_fit)
        self.tilt_high.valueChanged.connect(self.clear_fit)
        self.reload_curves()

    def reload_curves(self):
        self.saved = self.host.db.curves("over-ear", "in-ear", "synthetic")
        for combo, prompt, demo_key, demo_name, bundled in (
            (self.reference, "Select measurement…", "demo-ref", self.demo_reference.name,
             {key: row.reference for key, row in self.catalog.items()}),
            (self.target, "Select target…", "demo-target", self.demo_target.name, self.catalog_targets),
        ):
            previous = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(prompt, "")
            combo.addItem(demo_name, demo_key)
            for key, curve in bundled.items():
                combo.addItem(curve.name, key)
            for key, curve in self.saved.items():
                combo.addItem(f"{curve.name} · {curve.rig}", key)
            combo.setCurrentIndex(max(0, combo.findData(previous)))
            combo.blockSignals(False)
        self.select_curves()

    def curves(self):
        measurement = self.reference.currentData()
        target = self.target.currentData()
        entry = self.catalog.get(measurement)
        return (self.demo_reference if measurement == "demo-ref" else (entry.reference if entry else self.saved.get(measurement)),
                self.demo_target if target == "demo-target" else self.catalog_targets.get(target, self.saved.get(target)))

    def confirm_catalog(self):
        entry = catalog_match(self.host.preset.model)
        if entry is None:
            return self.host.notify("No bundled reference for the confirmed model. You can import your own compatible reference and target.")
        self.host.navigate(2)
        self.reference.setCurrentIndex(self.reference.findData(entry.id))
        self.target.setCurrentIndex(self.target.findData(entry.target_id))
        self.analyze()

    def select_curves(self):
        parts = []
        for role, curve in zip(("Reference", "Target"), self.curves()):
            if curve:
                parts.append(f"{role} · {curve.rig} · {curve.convention} · {curve.mode}\n"
                             f"{curve.source} · {curve.license} · SHA-256 {curve.source_hash[:12]}…")
        self.provenance.setText("\n".join(parts) if parts else "Select a measured curve and target or load the demo.")
        self.clear_fit()

    def clear_fit(self):
        had_fit = self.fit_selection is not None
        self.fit = None
        self.fit_selection = None
        self.serial += 1
        self.bands.setText("")
        if had_fit:
            self.show_preset(self.host.preset)
        self.redraw()

    def demo(self):
        self.reference.setCurrentIndex(self.reference.findData("demo-ref"))
        self.target.setCurrentIndex(self.target.findData("demo-target"))
        self.analyze()

    def rate(self):
        if self.host.player:
            return self.host.player.rate
        return (self.host.endpoint.rate or 48_000) if self.host.endpoint else 48_000

    def analyze(self):
        measurement, target = self.curves()
        if measurement is None or target is None:
            return self.host.notify("Choose both a reference and a target")
        revision = self.serial
        rate, count = self.rate(), self.count.value()
        bass, treble = self.tilt_low.value(), self.tilt_high.value()

        def fit():
            selected = tone_target(target, (bass, 0, 0, treble), rate) if bass or treble else target
            return fit_eq(measurement, selected, rate, count), selected

        def show(answer):
            self.fit_button.setEnabled(True)
            if revision != self.serial:
                return
            result, selected = answer
            self.fit = result
            self.fit_selection = (measurement, selected)
            self.bands.setText("\n".join(result.warnings))
            self.show_preset(Preset(measurement.name + " correction", result.filters, result.preamp,
                                    mode=measurement.mode, reference=measurement.source, target=selected.name,
                                    source_sha256=measurement.source_hash, target_sha256=selected.source_hash))
            self.host.notify("Correction ready for review")

        def failed(message):
            self.fit_button.setEnabled(True)
            self.host.notify(message)

        self.fit_button.setEnabled(False)
        self.host.notify("Fitting stable filters…", log=False)
        self.host.submit(fit, show, failed)

    def add_filter(self, band=None):
        if self.table.rowCount() >= 24:
            return
        band = band if isinstance(band, Filter) else Filter(1000, 1, 0)
        index = self.table.rowCount()
        self.table.insertRow(index)
        kind = QComboBox()
        kind.addItems(KINDS)
        kind.setCurrentText(band.kind)
        kind.currentIndexChanged.connect(self.redraw)
        self.table.setCellWidget(index, 0, kind)
        for column, value in enumerate((band.frequency, band.q, band.gain), 1):
            item = QTableWidgetItem(f"{value:.6g}")
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(index, column, item)
        self.redraw()

    def remove_filter(self):
        index = self.table.currentRow()
        if index >= 0:
            self.table.removeRow(index)
            self.redraw()

    def draft(self):
        filters = []
        for index in range(self.table.rowCount()):
            items = [self.table.item(index, column) for column in (1, 2, 3)]
            if any(item is None for item in items):
                raise ValueError("Finish filling in the filter row")
            kind = self.table.cellWidget(index, 0).currentText()
            filters.append(Filter(*(float(item.text()) for item in items), kind=kind))
        draft = replace(self.modified, filters=tuple(filters), preamp=self.preamp.value(), spatial=self.spatial.value() / 100)
        draft.pipeline(self.rate())
        return draft

    def redraw(self, *_):
        try:
            draft = self.draft()
            rate = self.rate()
            sos, preamp = draft.pipeline(rate)
        except ValueError as error:
            self.result.setText(str(error))
            return
        fit = self.fit
        if fit:
            f = fit.frequency
            eq = response_db(sos, f, rate)
            corrected = fit.reference + eq
            after = rms(fit.target - corrected, fit.weights)
            if self.signed.isChecked():
                series = (("Before", f, fit.target - fit.reference, GOLD), ("After", f, fit.target - corrected, MINT))
            else:
                series = (("Reference", f, fit.reference, GOLD), ("Target", f, fit.target, BLUE),
                          ("Predicted", f, corrected, MINT))
            uncertainty = fit.uncertainty_db
            center = fit.target - fit.reference if self.signed.isChecked() else fit.reference
            self.plot.show_series(*series, ribbon=(f, center, uncertainty, GOLD) if uncertainty is not None else None)
            self.result.setText(f"Weighted error {fit.before:.2f} → {after:.2f} dB RMS · octave baseline {fit.octave:.2f} dB\n"
                                f"Log-band coverage {fit.coverage:.0%} · alignment offset {fit.offset:+.1f} dB · applied preamp {preamp:.1f} dB")
            band_values = []
            for low, high, before, _ in fit.bands:
                indexes = (f >= low) & (f < high)
                current = np.average((fit.target - corrected)[indexes], weights=fit.weights[indexes])
                band_values.append(f"{low}–{high} Hz {before:+.1f} → {current:+.1f} dB")
            notes = (*fit.warnings, "Shading shows reported reference uncertainty.") if uncertainty is not None else fit.warnings
            self.bands.setText("  ·  ".join(band_values) + ("\n" + "\n".join(notes) if notes else ""))
        else:
            f = np.geomspace(20, min(20_000, 0.45 * rate), 350)
            self.plot.show_series(("EQ transfer", f, response_db(sos, f, rate), PURPLE))
            self.result.setText(f"Applied preamp {preamp:.1f} dB · {rate:,} Hz · {len(draft.filters)} filters")

    def show_preset(self, preset):
        self.modified = preset
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.preamp.setValue(preset.preamp)
        self.spatial.setValue(preset.spatial * 100)
        for band in preset.filters:
            self.add_filter(band)
        self.table.blockSignals(False)
        self.redraw()

    def set_preset(self, preset):
        self.fit = None
        self.fit_selection = None
        self.serial += 1
        self.bands.clear()
        self.show_preset(preset)

    def reset(self):
        self.set_preset(Preset(model=self.host.preset.model, mode=self.host.preset.mode))
        self.host.bypass.setChecked(True)
        self.host.update_intent()

    def apply(self):
        try:
            draft = self.draft()
        except ValueError as error:
            return self.host.notify(str(error))
        current = self.host.preset
        if self.fit_selection:
            measurement, target = self.fit_selection
            if measurement.form == "synthetic":
                return self.host.notify("Synthetic demo curves are for preview. Import your measurement to apply a correction.")
            if not current.model or current.mode.casefold() == "unknown":
                return self.host.notify("Confirm this endpoint's model and operating mode on the Devices page first")
            entry = next((item for item in self.catalog.values() if item.reference is measurement), None)
            if entry and not entry.matches(current.model):
                return self.host.notify(f"This reference requires the confirmed device model {entry.name}")
            if entry and ("wired" not in current.mode.casefold() or "bluetooth" in current.mode.casefold()):
                return self.host.notify("This reference is wired and passive. Confirm the correct wired operating mode before applying it.")
            message = (f"Apply {measurement.name} to {current.model}?\n\n"
                       f"Reference settings: {measurement.mode}\nEndpoint settings: {current.mode}\n\n"
                       "Confirm that the reference model, rig and operating mode are appropriate and the vendor EQ is as documented.")
            if QMessageBox.question(self.host, "Confirm reference suitability", message) != QMessageBox.StandardButton.Yes:
                return
            draft = replace(draft, reference=measurement.source, target=target.name,
                            source_sha256=measurement.source_hash, target_sha256=target.source_hash)
        elif not draft.filters and not draft.spatial and not any(draft.delay_ms):
            draft = replace(draft, name="Bypass")
        elif draft.name == "Bypass":
            draft = replace(draft, name="Manual equalizer")
        if self.host.install_preset(replace(draft, model=current.model, mode=current.mode), refresh_editor=False):
            self.host.notify("Saved the preset to the selected output")

    def import_curve(self):
        filename, _ = QFileDialog.getOpenFileName(self.host, "Import a response curve", "", "Curve files (*.csv *.txt *.tsv)")
        if not filename:
            return
        dialog = QDialog(self.host, windowTitle="Curve metadata")
        lay = QVBoxLayout(dialog)
        lay.addWidget(label("Use the measurement source's rig and compensation labels. Matching labels are required for comparison.", "hint", True))
        fields = form(lay)
        role = choose(fields, "Use as", ("Reference", "Target"))
        kind = choose(fields, "Form", ("over-ear", "in-ear"))
        rig = field(fields, "Rig")
        convention = field(fields, "Convention", "raw")
        source = field(fields, "Source", "User import")
        license = field(fields, "License", "Personal use")
        mode = field(fields, "Mode / vendor EQ", "Unknown")
        column = field(fields, "dB column", "")
        column.setPlaceholderText("AutoEq example: raw or target")
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        lay.addWidget(actions)
        if not dialog.exec():
            return
        arguments = dict(rig=rig.text(), convention=convention.text(), form=kind.currentText(),
                         source=source.text(), license=license.text(), mode=mode.text(), column=column.text())
        selection = self.reference if role.currentIndex() == 0 else self.target

        def loaded(curve):
            key = self.host.db.save_curve(curve)
            self.reload_curves()
            selection.setCurrentIndex(selection.findData(key))
            self.host.notify(f"Imported {curve.name}")

        self.host.submit(lambda: read_curve(Path(filename), **arguments), loaded)

    def custom_target(self):
        base, _ = self.curves()
        if not base or base.form == "synthetic":
            return self.host.notify("Import and select a measured reference first")
        dialog = QDialog(self.host, windowTitle="Custom target anchors")
        lay = QVBoxLayout(dialog)
        lay.addWidget(label("Enter absolute dB anchors in the reference rig's convention. A flat curve suits a flat-compensated reference. Raw ear-simulator responses generally need shaped targets.", "hint", True))
        fields = form(lay)
        name = field(fields, "Target name", "My target")
        anchors = field(fields, "Hz:dB pairs", "20:0, 300:0, 1000:0, 20000:0")
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        lay.addWidget(actions)
        if not dialog.exec():
            return
        try:
            pairs = np.asarray([tuple(float(n) for n in pair.split(":")) for pair in anchors.text().split(",")])
            curve = Curve(name.text(), pairs[:, 0], pairs[:, 1], base.rig, base.convention, base.form,
                          "Local custom target", "User authored", sha256(anchors.text().encode()).hexdigest(), mode="Target")
        except (ValueError, IndexError) as error:
            return self.host.notify(str(error))
        key = self.host.db.save_curve(curve)
        self.reload_curves()
        self.target.setCurrentIndex(self.target.findData(key))

    def remove_curve(self):
        from PySide6.QtWidgets import QInputDialog

        if not self.saved:
            return self.host.notify("There are no saved headphone curves")
        choices = {f"{curve.name} · {key[:8]}": key for key, curve in self.saved.items()}
        selected, proceed = QInputDialog.getItem(self.host, "Remove stored curve", "Curve", list(choices), editable=False)
        if proceed:
            self.host.db.remove_curve(choices[selected])
            self.reload_curves()

    def import_preset(self):
        filename, _ = QFileDialog.getOpenFileName(self.host, "Import preset", "", "Presets (*.json *.txt)")
        if filename:
            try:
                with Path(filename).open(encoding="utf-8-sig") as handle:
                    text = handle.read(131073)
                if len(text) > 131072:
                    raise ValueError("Preset is too large")
                preset = Preset.unpack(text) if Path(filename).suffix.casefold() == ".json" else Preset.from_peq(text, Path(filename).stem)
                self.set_preset(preset)
            except (OSError, TypeError, KeyError, ValueError) as error:
                self.host.notify(f"Could not import preset: {error}")

    def export_preset(self):
        try:
            draft = self.draft()
        except ValueError as error:
            return self.host.notify(str(error))
        if self.fit_selection and self.fit_selection[0].form == "synthetic":
            return self.host.notify("The simulated correction is for preview. Import a device reference to export a preset.")
        filename, filetype = QFileDialog.getSaveFileName(self.host, "Export preset", "auralis-preset.json",
                                                         "Auralis preset (*.json);;Human-readable PEQ (*.txt)")
        if filename:
            try:
                text = draft.text() if "*.txt" in filetype else draft.pack() + "\n"
                Path(filename).write_text(text, encoding="utf-8")
                self.host.notify("Preset exported")
            except (ValueError, OSError) as error:
                self.host.notify(str(error))
