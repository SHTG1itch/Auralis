"""Local listening trials with blind order and headphone-specific history."""

from dataclasses import replace
from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QComboBox, QFileDialog, QMessageBox
import soundfile as sf

from .audio import Source
from .equalizer_ui import spin
from .preferences import NAMES, estimate, new_pair, practice_signal, render_pair, tone_filters
from .widgets import button, card, form, label, row


class PreferencePage:
    def __init__(self, host):
        self.host = host
        self.rng = np.random.default_rng()
        self.path = None
        self.clip = None
        self.trial = None
        self.heard = set()
        self.last = None
        self.revision = 0
        lay = host.page("Preferences", "Compare two versions of the same audio. Auralis learns from the choices you make here.")
        widget, inside = card("Blind listening")
        fields = form(inside)
        self.context = QComboBox()
        fields.addRow("Listening context", self.context)
        self.context.currentIndexChanged.connect(self.route_changed)
        self.excerpt_start = spin(fields, "Music excerpt start (seconds)", 0, 7200, 1, 0)
        self.source = label("Generated listening signal", "hint", True)
        inside.addWidget(self.source)
        self.new = button("Prepare trial", self.prepare, "primary")
        inside.addLayout(row(button("Use generated audio", self.use_generated), button("Use local music…", self.use_file), self.new))

        self.a = button("Hear A", lambda: self.play("A"))
        self.b = button("Hear B", lambda: self.play("B"))
        self.repeat = button("Repeat last", self.replay)
        inside.addLayout(row(self.a, self.b, self.repeat))
        self.choice = tuple(button(text, lambda checked=False, choice=value: self.record(choice)) for text, value in
                            (("Prefer A", "A"), ("Prefer B", "B"), ("Indifferent", "indifferent"), ("Skip", "skip")))
        inside.addLayout(row(*self.choice))
        self.blind_status = label("Prepare a trial to start. Listen to both versions before choosing.", "hint", True)
        inside.addWidget(self.blind_status)
        lay.addWidget(widget)

        widget, inside = card("Learned tone")
        self.result = label("", "route", True)
        self.details = label("", "hint", True)
        inside.addWidget(self.result)
        inside.addWidget(self.details)
        inside.addLayout(row(button("Apply learned tone", self.apply, "primary"), button("Reset this history…", self.reset)))
        lay.addWidget(widget)
        lay.addStretch()
        self.reload_contexts("Everyday")
        self.controls()

    def reload_contexts(self, selected):
        self.context.clear()
        self.context.addItems(dict.fromkeys(("Everyday", *self.host.db.contexts())))
        self.context.setCurrentText(selected)
        self.route_changed()

    def key(self):
        return self.host.endpoint.id if self.host.endpoint else None, self.context.currentText() or "Everyday"

    def history(self):
        endpoint, context = self.key()
        return self.host.db.trials(endpoint, context) if endpoint else []

    def route_changed(self, *_):
        self.revision += 1
        self.clip = self.trial = self.last = None
        self.heard = set()
        self.controls()
        self.paint_estimate()

    def controls(self):
        ready = self.clip is not None
        self.a.setEnabled(ready)
        self.b.setEnabled(ready)
        self.repeat.setEnabled(ready and self.last is not None)
        for item in self.choice[:3]:
            item.setEnabled(ready and len(self.heard) == 2)
        self.choice[3].setEnabled(ready)

    def paint_estimate(self):
        result = estimate(self.history())
        self.result.setText("  ·  ".join(f"{name} {gain:+.1f} dB" for name, gain in zip(NAMES, result.theta)))
        error = ", ".join(f"±{value:.1f}" for value in result.uncertainty)
        scores = (f"Held-out choices {result.accuracy:.0%} · fixed {result.baseline:.0%} · majority {result.majority:.0%}"
                  if result.held_out else "Held-out comparison becomes available after a repeated trial.")
        if result.held_out >= 4 and result.accuracy <= max(result.baseline, result.majority):
            scores += "\nChoices are still inconsistent with the learned tone."
        self.details.setText(f"Training choices {result.trials} · held-out repeats {result.held_out}\n"
                             f"Estimated standard errors (dB): {error}\n{scores}")

    def use_generated(self):
        self.path = None
        self.source.setText("Generated listening signal")

    def use_file(self):
        filename, _ = QFileDialog.getOpenFileName(self.host, "Select your local test music", "", "WAV and FLAC (*.wav *.flac)")
        if filename:
            self.path = Path(filename)
            self.source.setText(self.path.name)

    def prepare(self):
        endpoint, _ = self.key()
        if not endpoint:
            return self.host.notify("Select an output before starting a listening trial")
        self.route_changed()
        revision = self.revision
        pair = new_pair(self.history(), self.rng)
        path = self.path
        start = self.excerpt_start.value()
        base = self.host.preset.filters if not self.host.bypass.isChecked() else ()
        self.new.setEnabled(False)
        self.blind_status.setText("Preparing two level-matched versions…")

        def work():
            if path:
                with sf.SoundFile(path) as file:
                    if file.format not in {"WAV", "WAVEX", "FLAC"} or file.channels not in (1, 2):
                        raise ValueError("Use a mono or stereo WAV/FLAC excerpt")
                    rate = file.samplerate
                    file.seek(min(round(rate * start), len(file)))
                    audio = file.read(min(7 * rate, len(file) - file.tell()), dtype="float32", always_2d=True)
            else:
                rate = 48_000
                audio = practice_signal(rate)
            return rate, render_pair(audio, rate, pair, base)

        def ready(answer):
            self.new.setEnabled(True)
            if revision != self.revision:
                return
            self.trial = pair
            self.clip = answer
            self.controls()
            self.blind_status.setText("Ready. Start either version at the same playback volume.")

        def failed(error):
            self.new.setEnabled(True)
            self.blind_status.setText(error)

        self.host.submit(work, ready, failed)

    def play(self, version):
        if not self.clip:
            return
        rate, samples = self.clip
        if self.host.start_audio(Source(samples=samples[version == "B"], rate=rate), neutral=True):
            self.heard.add(version)
            self.last = version
            self.controls()
            self.blind_status.setText(f"Playing {version}. You can switch or repeat the excerpt.")

    def replay(self):
        if self.last:
            self.play(self.last)

    def record(self, choice):
        if not self.trial or (choice != "skip" and len(self.heard) != 2):
            return
        if self.host.active_source and self.host.active_source.samples is not None:
            self.host.stop_audio()
        endpoint, context = self.key()
        if endpoint and choice != "skip":
            self.host.db.record_trial(endpoint, context, dict(self.trial, choice=choice))
        self.route_changed()
        self.blind_status.setText("Trial skipped. Prepare another when ready." if choice == "skip" else
                                  "Choice stored locally. Prepare another trial to continue.")

    def apply(self):
        if not self.host.endpoint:
            return self.host.notify("Select an output before applying learned preferences")
        result = estimate(self.history())
        if result.trials < 4:
            return self.host.notify("Complete four listening choices before applying a learned tone")
        preset = replace(self.host.preset, preference_filters=tone_filters(result.theta), preference_context=self.key()[1])
        if self.host.install_preset(preset):
            self.host.notify("Applied learned tone with automatic headroom")

    def reset(self):
        endpoint, context = self.key()
        if not endpoint:
            return
        if QMessageBox.question(self.host, "Reset listening history", f"Delete trial history for {context} on this device?") != QMessageBox.StandardButton.Yes:
            return
        self.host.db.reset_trials(endpoint, context)
        if self.host.preset.preference_context == context:
            self.host.install_preset(replace(self.host.preset, preference_filters=(), preference_context=""))
        self.route_changed()
        self.host.notify("Deleted this device and context's trial history")
