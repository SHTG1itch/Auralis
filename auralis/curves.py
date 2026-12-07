"""Versioned local curves and documented CSV/REW import."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import csv
import json
from pathlib import Path
import re

import numpy as np


@dataclass(frozen=True)
class Curve:
    name: str
    frequency: np.ndarray
    db: np.ndarray
    rig: str
    convention: str
    form: str
    source: str
    license: str
    source_hash: str
    uncertainty: np.ndarray | None = None
    mode: str = "Unknown"
    revision: int = 1

    def __post_init__(self):
        if self.form not in {"over-ear", "in-ear", "room", "synthetic"}:
            raise ValueError("Unsupported curve form")
        if not all(str(value).strip() for value in (self.name, self.rig, self.convention, self.source, self.license)):
            raise ValueError("Curve name, rig, convention, source and license are required")
        if not re.fullmatch(r"[0-9a-f]{64}", self.source_hash) or self.revision != 1:
            raise ValueError("Unsupported curve revision or invalid SHA-256")
        for name in ("frequency", "db", "uncertainty"):
            value = getattr(self, name)
            if value is not None:
                data = np.array(value, dtype=float, copy=True)
                data.setflags(write=False)
                object.__setattr__(self, name, data)
        f, db = self.frequency, self.db
        if f.ndim != 1 or not 4 <= len(f) <= 150_000 or f.shape != db.shape:
            raise ValueError("A curve needs 4–150,000 matching frequency and dB samples")
        if not (np.isfinite(f).all() and np.isfinite(db).all() and f[0] > 0
                and (np.diff(f) > 0).all() and (abs(db) <= 350).all()):
            raise ValueError("Curve samples must be finite and sorted by strictly increasing positive frequency")
        uncertainty = self.uncertainty
        if uncertainty is not None and (uncertainty.shape != f.shape
                or not np.isfinite(uncertainty).all() or (uncertainty < 0).any()):
            raise ValueError("Uncertainty must be finite, nonnegative and provided for every sample")

    def pack(self) -> str:
        record = asdict(self)
        for key in ("frequency", "db", "uncertainty"):
            if record[key] is not None:
                record[key] = record[key].tolist()
        return json.dumps(record, allow_nan=False, separators=(",", ":"))

    @classmethod
    def unpack(cls, payload: str) -> "Curve":
        return cls(**json.loads(payload))


def read_curve(path: Path, *, rig: str, convention: str, form: str, source: str,
               license: str, mode: str = "Unknown", column: str = "") -> Curve:
    with path.open("rb") as handle:
        raw = handle.read(16_000_001)
    if len(raw) > 16_000_000:
        raise ValueError("Curve file exceeds 16 MB")
    lines = raw.decode("utf-8-sig").splitlines()
    positions = None
    rows = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("*", "#", ";")):
            continue
        parts = (next(csv.reader([line], delimiter="," if "," in line else "\t"))
                 if "," in line or "\t" in line else line.split())
        if positions is None:
            try:
                float(parts[0])
            except ValueError:
                names = [re.sub(r"[^a-z0-9]", "", part.lower()) for part in parts]
                f_names = {"frequency", "frequencyhz", "freq", "freqhz", "hz"}
                y_names = ({re.sub(r"[^a-z0-9]", "", column.lower())} if column
                           else {"db", "spl", "spldb", "magnitudedb", "amplitudedb"})
                f_col = next((i for i, name in enumerate(names) if name in f_names), None)
                y_col = next((i for i, name in enumerate(names) if name in y_names), None)
                if f_col is None or y_col is None:
                    raise ValueError("Use frequency_hz,spl_db or choose the dB column explicitly") from None
                u_col = next((i for i, name in enumerate(names) if name == "uncertaintydb"), None)
                positions = (f_col, y_col) if u_col is None else (f_col, y_col, u_col)
                continue
            if column:
                raise ValueError("A named dB column requires a header")
            positions = (0, 1)  # REW text exports may also contain a phase column.
        try:
            rows.append(tuple(float(parts[i]) for i in positions))
        except (ValueError, IndexError):
            raise ValueError("Malformed numeric row in curve") from None
    if not rows:
        raise ValueError("No curve samples found")
    points = np.asarray(sorted(rows))
    return Curve(path.stem, points[:, 0], points[:, 1], rig.strip(), convention.strip(), form,
                 source, license, sha256(raw).hexdigest(),
                 points[:, 2] if points.shape[1] == 3 else None, mode)
