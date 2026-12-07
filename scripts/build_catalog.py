"""Rebuild the CC BY headphone catalog from the six pinned SBAF source exports."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from auralis.dsp import Filter, compile_sos, response_db


REVISION = "7b33e41be47ccb57a59e1a88c48b367eb7329494"
URL = "https://github.com/superbestaudiofriends/headphone-measurements-frequency-response"
TARGET = "sbaf-mini-dsp-ears-3-2-neutral"
HOUSE = "sbaf-mini-dsp-ears-3-2-house"
LICENSE = "SBAF / HPDB, CC BY 4.0"
ROWS = (
    ("sennheiser-hd600", "Sennheiser", "HD 600", ["HD600"], "cEAR32-Sennheiser-HD600"),
    ("focal-clear-mg", "Focal", "Clear Mg", ["Clear Mg"], "cEARS32-Focal-ClearMg"),
    ("zmf-aeolus", "ZMF", "Aeolus", ["Aeolus"], "cEAR32-ZMF-Aeolus"),
)


def generate(source_dir):
    common = dict(rig="SBAF miniDSP EARS 3.2", convention="SBAF 3.2 compensated", form="over-ear")
    grid = np.geomspace(20, 20_000, 241)
    measurements = []
    for key, manufacturer, model, aliases, stem in ROWS:
        paths = [source_dir / f"{stem}-{ch}.txt" for ch in "LR"]
        raw = [path.read_bytes() for path in paths]
        channels = [np.loadtxt(path) for path in paths]
        start = max(channel[0, 0] for channel in channels)
        end = min(channel[-1, 0] for channel in channels)
        frequency = grid[(grid >= start) & (grid <= end)]
        left, right = (np.interp(np.log(frequency), np.log(channel[:, 0]), channel[:, 1]) for channel in channels)
        curve = dict(name=f"{manufacturer} {model} · SBAF", frequency=np.round(frequency, 3).tolist(),
                     db=np.round((left + right) / 2, 3).tolist(),
                     uncertainty=np.round(abs(left - right) / 2, 3).tolist(),
                     source=f"SBAF / HPDB · {URL}/tree/{REVISION}", license=LICENSE,
                     source_hash=sha256(b"".join(raw)).hexdigest(), mode="Wired, passive", **common)
        measurements.append(dict(profile_id=f"{key}-sbaf-passive-v1", manufacturer=manufacturer,
                                 model=model, aliases=aliases, form_factor="over_ear",
                                 mode=dict(transport="wired", anc="none", vendor_eq="none"),
                                 source_files={path.name: sha256(data).hexdigest() for path, data in zip(paths, raw)},
                                 measurement=curve, compatible_target_ids=[TARGET, HOUSE], revision=1))
    target = dict(name="SBAF 3.2 neutral (compensated)", frequency=np.round(grid, 3).tolist(), db=[0] * len(grid),
                  source=f"SBAF compensation reference · {URL}/tree/{REVISION}", license="Auralis analytic target",
                  source_hash=sha256(b"SBAF 3.2 compensated neutral, 0 dB from 20 to 20000 Hz, v1").hexdigest(),
                  mode="Target", **common)
    shape = response_db(compile_sos((Filter(100, 0.7, 4.5, "low_shelf"),
                                     Filter(5500, 0.7, -1.5, "high_shelf")), 48_000), grid, 48_000)
    house = dict(target, name="Auralis house (SBAF 3.2)", db=np.round(shape, 3).tolist(),
                 source="Auralis bass and treble shelves relative to the SBAF neutral baseline",
                 source_hash=sha256(b"SBAF neutral + Auralis 100 Hz 4.5 dB, 5500 Hz -1.5 dB, v1").hexdigest())
    return {"version": 1, "measurements": measurements, "targets": {TARGET: target, HOUSE: house}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=Path("auralis/data/headphones.json"))
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Keep each independently attributed profile on a single line.
    bundle = generate(args.source)
    records = ",\n".join(f"    {json.dumps(item, ensure_ascii=False)}" for item in bundle["measurements"])
    target = json.dumps(bundle["targets"], ensure_ascii=False)
    args.output.write_text(f'{{\n  "version": 1,\n  "measurements": [\n{records}\n  ],\n  "targets": {target}\n}}\n',
                           encoding="utf-8")


if __name__ == "__main__":
    main()
