"""Portable presets and local device, measurement and trial storage."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sqlite3

from .curves import Curve
from .dsp import Filter, compile_sos, safe_preamp


@dataclass(frozen=True)
class Preset:
    name: str = "Bypass"
    filters: tuple[Filter, ...] = ()
    preamp: float = -3
    mode: str = "Unknown"
    model: str = ""
    reference: str = ""
    target: str = ""
    spatial: float = 0
    delay_ms: tuple[float, float] = (0, 0)
    version: int = 1
    preference_filters: tuple[Filter, ...] = ()
    preference_context: str = ""

    def pipeline(self, rate):
        if (self.version != 1 or not self.name.strip() or not 0 <= self.spatial <= 0.25
                or len(self.delay_ms) != 2 or not all(0 <= value <= 30 for value in self.delay_ms)):
            raise ValueError("Unsupported or invalid preset")
        sos = compile_sos(self.filters + self.preference_filters, rate)
        # Widening uses M +/- (1 + width) S, whose stereo peak bound is 1 + width.
        from math import log10
        return sos, safe_preamp(sos, rate, self.preamp) - 20 * log10(1 + self.spatial)

    def pack(self):
        return json.dumps(asdict(self), indent=2, allow_nan=False)

    @classmethod
    def unpack(cls, text):
        raw = json.loads(text)
        if raw.get("version") != 1:
            raise ValueError("Unsupported preset version")
        raw["filters"] = tuple(Filter(**row) for row in raw["filters"])
        raw["preference_filters"] = tuple(Filter(**row) for row in raw.get("preference_filters", ()))
        raw["delay_ms"] = tuple(raw.get("delay_ms", (0, 0)))
        preset = cls(**raw)
        preset.pipeline(48_000)
        return preset

    def text(self):
        _, preamp = self.pipeline(48_000)
        types = {"bell": "PK", "low_shelf": "LS", "high_shelf": "HS",
                 "low_pass": "LPQ", "high_pass": "HPQ"}
        lines = [f"Preamp: {preamp:.2f} dB"]
        for index, band in enumerate(self.filters + self.preference_filters, 1):
            settings = f"Gain {band.gain:.2f} dB Q {band.q:.3f}"
            if band.kind.endswith("pass"):
                settings = f"Q {band.q:.3f}"
            elif band.kind.endswith("shelf"):
                settings = f"Gain {band.gain:.2f} dB"
            lines.append(f"Filter {index}: ON {types[band.kind]} Fc {band.frequency:.1f} Hz {settings}")
        return "\n".join(lines) + "\n"


MODELS = {"wh1000xm4c": "Sony WH-1000XM4C", "wh1000xm4": "Sony WH-1000XM4"}


def model_candidates(name):
    from .catalog import bundled_catalog, normalized

    cleaned = normalized(name)
    for alias, model in MODELS.items():
        if alias in cleaned:
            return (model,)
    if "1000xm" in cleaned:
        return tuple(MODELS.values())
    return tuple(entry.name for entry in bundled_catalog()[0].values()
                 if any(normalized(alias) in cleaned for alias in (entry.name, *entry.aliases)))


class Library:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS presets (endpoint TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS curves (id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS trials (
                    id INTEGER PRIMARY KEY, endpoint TEXT NOT NULL, context TEXT NOT NULL,
                    recorded TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS contexts (
                    name TEXT PRIMARY KEY, notes TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, data TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_preset(self, endpoint, preset: Preset):
        if not endpoint:
            raise ValueError("Select a Windows endpoint first")
        preset.pipeline(48_000)
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO presets VALUES (?, ?)", (endpoint, preset.pack()))

    def preset(self, endpoint):
        with self.connect() as db:
            row = db.execute("SELECT data FROM presets WHERE endpoint = ?", (endpoint,)).fetchone()
        return Preset.unpack(row[0]) if row else None

    def forget_preset(self, endpoint):
        with self.connect() as db:
            db.execute("DELETE FROM presets WHERE endpoint = ?", (endpoint,))

    def save_curve(self, curve: Curve):
        data = curve.pack()
        from hashlib import sha256
        curve_id = sha256(data.encode()).hexdigest()
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO curves VALUES (?, ?)", (curve_id, data))
        return curve_id

    def curves(self):
        with self.connect() as db:
            rows = db.execute("SELECT id, data FROM curves ORDER BY rowid").fetchall()
        return {key: Curve.unpack(data) for key, data in rows}

    def remove_curve(self, key):
        with self.connect() as db:
            db.execute("DELETE FROM curves WHERE id = ?", (key,))

    def record_trial(self, endpoint, context, data):
        with self.connect() as db:
            db.execute("INSERT INTO trials(endpoint, context, data) VALUES (?, ?, ?)",
                       (endpoint, context, json.dumps(data, allow_nan=False)))

    def trials(self, endpoint, context):
        with self.connect() as db:
            rows = db.execute("SELECT data FROM trials WHERE endpoint = ? AND context = ? ORDER BY id",
                              (endpoint, context)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def reset_trials(self, endpoint, context):
        with self.connect() as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("DELETE FROM trials WHERE endpoint = ? AND context = ?", (endpoint, context))

    def save_context(self, name, notes):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO contexts VALUES (?, ?)", (name, notes))

    def contexts(self):
        with self.connect() as db:
            return dict(db.execute("SELECT name, notes FROM contexts ORDER BY name"))

    def setting(self, key):
        with self.connect() as db:
            row = db.execute("SELECT data FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_setting(self, key, data):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(data, allow_nan=False)))
