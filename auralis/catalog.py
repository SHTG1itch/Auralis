"""Pinned, bundled headphone references and rig-compatible targets."""

from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
import json
import re

from .curves import Curve


def normalized(text):
    return re.sub(r"[^a-z0-9]", "", text.casefold())


@dataclass(frozen=True)
class CatalogEntry:
    id: str
    manufacturer: str
    model: str
    aliases: tuple[str, ...]
    reference: Curve
    target_id: str

    @property
    def name(self):
        return f"{self.manufacturer} {self.model}"

    def matches(self, text):
        return normalized(text) in {normalized(value) for value in (self.name, *self.aliases)}


@lru_cache
def bundled_catalog():
    resource = files("auralis").joinpath("data", "headphones.json")
    catalog = json.loads(resource.read_text(encoding="utf-8"))
    if catalog["version"] != 1:
        raise ValueError("Unsupported bundled catalog version")
    targets = {key: Curve(**curve) for key, curve in catalog["targets"].items()}
    entries = {}
    for row in catalog["measurements"]:
        key = row["profile_id"]
        entries[key] = CatalogEntry(key, row["manufacturer"], row["model"], tuple(row["aliases"]),
                                    Curve(**row["measurement"]), row["compatible_target_ids"][0])
    return entries, targets


def catalog_match(model):
    return next((entry for entry in bundled_catalog()[0].values() if entry.matches(model)), None)
