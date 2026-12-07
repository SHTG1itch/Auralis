"""Portable presets and local device, measurement and trial storage."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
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
    source_sha256: str = ""
    target_sha256: str = ""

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

    @classmethod
    def from_peq(cls, text, name):
        """Read a supported Equalizer APO/AutoEq filter list at the portable safety bounds."""
        number = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))"
        band_pattern = re.compile(rf"Filter\s+\d+\s*:\s*(ON|OFF)\s+(PK|LS|HS|LPQ|HPQ)\s+Fc\s+{number}\s+Hz"
                                  rf"(?:\s+Gain\s+{number}\s+dB)?(?:\s+Q\s+{number})?", re.I)
        preamp_pattern = re.compile(rf"Preamp\s*:\s*{number}\s+dB", re.I)
        kinds = {"PK": "bell", "LS": "low_shelf", "HS": "high_shelf", "LPQ": "low_pass", "HPQ": "high_pass"}
        filters = []
        preamp = -3.0
        for line in text.splitlines():
            clean = line.partition("#")[0].strip()
            if not clean:
                continue
            if match := preamp_pattern.fullmatch(clean):
                preamp = float(match[1])
            elif match := band_pattern.fullmatch(clean):
                enabled, kind, hz, gain, q = match.groups()
                kind = kind.upper()
                if enabled.upper() == "ON":
                    if (kind == "PK" and (gain is None or q is None)) or (kind.endswith("Q") and q is None):
                        raise ValueError("Missing gain or Q in PEQ filter")
                    if kind in {"LS", "HS"} and q is not None and not 0.695 <= float(q) <= 0.715:
                        raise ValueError("The portable shelf type supports the standard non-resonant slope only")
                    filters.append(Filter(float(hz), float(q or 0.707), float(gain or 0), kinds[kind]))
            else:
                raise ValueError(f"Unsupported PEQ directive: {clean[:85]}")
        preset = cls(name, tuple(filters), preamp)
        preset.pipeline(48_000)
        return preset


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

    def curves(self, *forms):
        with self.connect() as db:
            sql = "SELECT id, data FROM curves"
            if forms:
                sql += " WHERE json_extract(data, '$.form') IN (" + ",".join("?" for _ in forms) + ")"
            rows = db.execute(sql + " ORDER BY rowid", forms).fetchall()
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
