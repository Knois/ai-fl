"""What the installed Serum 2 accepts, learned from the presets it ships with.

Xfer does not document the format, so the factory presets are the only
authority that matches the installed version: parameter names, value ranges,
enum options, modulation target ids and the shape of an untouched module all
come from them.
"""

from __future__ import annotations

import json
import os
import re
import struct
from collections import Counter, defaultdict
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import soundfile

from .container import Preset, PresetError, read

ROOT = Path(
    os.environ.get("SERUM2_PRESETS_DIR", "/Library/Audio/Presets/Xfer Records/Serum 2 Presets")
)

# Earlier versions number some modulation targets differently.
MIN_VERSION = 4.0
NOISES = "Samples/Factory Non-Tonal/Noises"
NOISE_TYPES = {".wav", ".flac", ".aif", ".aiff"}

ENGINES = {0: "WTOsc", 1: "WTOsc", 2: "WTOsc", 3: "NoiseOsc", 4: "SubOsc"}


def normalize(name: str) -> str:
    return re.sub(r"[\s_]", "", name.removeprefix("kParam")).lower()


def snake(name: str) -> str:
    name = name.removeprefix("kParam")
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


@dataclass
class Param:
    key: str
    count: int = 0
    low: float | None = None
    high: float | None = None
    integral: bool = True
    options: Counter[str] = field(default_factory=Counter)

    def observe(self, value: float | str) -> None:
        self.count += 1
        if isinstance(value, str):
            self.options[value] += 1
            return
        self.low = value if self.low is None else min(self.low, value)
        self.high = value if self.high is None else max(self.high, value)
        self.integral = self.integral and float(value).is_integer()

    @property
    def is_flag(self) -> bool:
        """Serum omits defaults, so a switch only ever shows its other state."""
        return not self.options and self.low == self.high and self.low in (0.0, 1.0)

    @property
    def bounds(self) -> tuple[float, float]:
        """The observed range, rounded out to the knob scale it evidently sits on."""
        if self.low is None or self.high is None:
            raise PresetError(f"{self.key} takes no number")
        if 0 <= self.low and self.high <= 1:
            return 0.0, 1.0
        if 0 <= self.low and 60 < self.high <= 100:
            return 0.0, 100.0
        if -100 <= self.low < 0 and 60 < max(-self.low, self.high) <= 100:
            return -100.0, 100.0
        return (0.0 if 0 < self.low < 0.1 else self.low), self.high


@dataclass
class Catalog:
    params: dict[str, dict[str, Param]]
    targets: dict[tuple[str, str], tuple[str, int]]
    tables: dict[str, dict[str, int]]
    impulses: dict[str, dict[str, int]]
    fx_types: dict[str, dict[str, Any]]
    blank: Preset
    noises: dict[str, Path]

    def param(self, scopes: tuple[str, ...], name: str) -> tuple[str, Param]:
        wanted = normalize(name)
        for scope in scopes:
            if found := self.params.get(scope, {}).get(wanted):
                return scope, found
        known = sorted(snake(p.key) for scope in scopes for p in self.params.get(scope, {}).values())
        raise PresetError(f"unknown parameter {name!r} for {scopes[0]}; known: {', '.join(known)}")


def preset_files(root: Path = ROOT) -> Iterator[Path]:
    return iter(sorted((root / "Presets").rglob("*.SerumPreset")))


def fx_name(unit: dict[str, Any]) -> str:
    return next(key for key in unit if key.startswith("FX"))


def _file_meta(node: dict[str, Any]) -> tuple[int, int, int] | None:
    meta = node.get("numFrames"), node.get("sampleRate"), node.get("numChannels")
    return None if None in meta else meta  # type: ignore[return-value]


def noise_meta(path: Path) -> dict[str, int]:
    """What a preset stores about a noise sample next to its name."""
    try:
        info = soundfile.info(path)
    except soundfile.LibsndfileError as exc:
        raise PresetError(f"cannot read the noise sample {path.name}: {exc}") from exc
    return _meta_dict((info.frames, info.samplerate, info.channels))


def _wav_meta(path: Path) -> tuple[int, int, int] | None:
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    pos, channels, rate, width, size = 12, 0, 0, 0, None
    while pos + 8 <= len(data):
        chunk, length = data[pos : pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        if chunk == b"fmt ":
            _, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", data, pos + 8)
            width = channels * bits // 8
        elif chunk == b"data":
            size = length
        pos += 8 + length + (length & 1)
    return (size // width, rate, channels) if size and width else None


def _meta_dict(meta: tuple[int, int, int]) -> dict[str, int]:
    return dict(zip(("numFrames", "sampleRate", "numChannels"), meta, strict=True))


class _Scan:
    def __init__(self) -> None:
        self.params: dict[str, dict[str, Param]] = defaultdict(dict)
        self.targets: dict[tuple[str, str], Counter[tuple[str, int]]] = defaultdict(Counter)
        self.tables: dict[str, Counter[tuple[int, int, int]]] = defaultdict(Counter)
        self.impulses: dict[str, Counter[tuple[int, int, int]]] = defaultdict(Counter)
        self.fx: dict[str, Counter[str]] = defaultdict(Counter)
        self.modules: dict[str, Counter[str]] = defaultdict(Counter)
        self.noises: set[str] = set()
        self.files = 0

    def observe(self, scope: str, node: Any) -> None:
        params = node.get("plainParams") if isinstance(node, dict) else None
        if isinstance(params, dict):
            for key, value in params.items():
                self.params[scope].setdefault(normalize(key), Param(key)).observe(value)

    def add(self, tree: dict[str, Any]) -> None:
        self.files += 1
        for name, node in tree.items():
            base = name.rstrip("0123456789")
            if base == "Oscillator":
                self._oscillator(int(name[len(base) :]), node)
            elif base == "FXRack":
                for unit in node["FX"] or []:
                    self._fx(unit)
            elif base == "ModSlot":
                if "destModuleParamName" in node:
                    key = node["destModuleParamName"]
                    target = node["destModuleTypeString"], normalize(key)
                    self.targets[target][key, node["destModuleParamID"]] += 1
            self.observe(base, node)
            self.modules[name][json.dumps(node, sort_keys=True)] += 1

    def _oscillator(self, index: int, node: dict[str, Any]) -> None:
        for key, engine in node.items():
            if key == "plainParams" or not isinstance(engine, dict):
                continue
            self.observe(key.rstrip("0123456789"), engine)
            self.modules[f"{key}:engine"][json.dumps(engine, sort_keys=True)] += 1
            if path := engine.get("relativePathToNoiseSample"):
                self.noises.add(path.lstrip("/"))
            if (meta := _file_meta(engine)) and (path := engine.get("relativePathToWT")):
                self.tables[path.lstrip("/")][meta] += 1

    def _fx(self, unit: dict[str, Any]) -> None:
        name = fx_name(unit)
        self.observe(name, unit[name])
        shell = {**unit, name: {k: v for k, v in unit[name].items() if k != "plainParams"}}
        self.fx[name][json.dumps(shell, sort_keys=True)] += 1
        if (meta := _file_meta(unit[name])) and (path := unit[name].get("relativePathToIR")):
            self.impulses[path][meta] += 1

    def blank_tree(self) -> dict[str, Any]:
        """Every module in the state most presets leave it in."""
        untouched = {"plainParams": "default"}
        tree: dict[str, Any] = {}
        for name, states in self.modules.items():
            if ":" in name or sum(states.values()) != self.files:
                continue
            # Without a number the same word is editor state: ClipPlayer vs ClipPlayer0.
            base = name.rstrip("0123456789") if name[-1].isdigit() else ""
            if base in ("ModSlot", "Macro", "RoutingSlot", "Arp", "ClipPlayer", "Global"):
                tree[name] = dict(untouched)
            elif base == "MidiClip":
                tree[name] = {"clip": {}, **untouched}
            elif base == "FXRack":
                tree[name] = {"FX": [], "displayName": "", **untouched}
            elif base == "Oscillator":
                tree[name] = dict(untouched)
            else:
                tree[name] = json.loads(states.most_common(1)[0][0])
        for name, states in self.modules.items():
            engine, _, kind = name.partition(":")
            if kind:
                slot = int(re.sub(r"\D", "", engine))
                tree[f"Oscillator{slot}"][engine] = json.loads(states.most_common(1)[0][0])
        return tree


@lru_cache(maxsize=1)
def load(root: Path = ROOT) -> Catalog:
    scan = _Scan()
    header: dict[str, Any] = {}
    for path in preset_files(root):
        if path.is_relative_to(root / "Presets" / "User"):
            continue
        preset = read(path)
        if preset.header["version"] >= MIN_VERSION:
            scan.add(preset.tree)
            if preset.header["version"] == MIN_VERSION:
                header = header or preset.header
    if not header:
        raise PresetError(f"no Serum 2 factory presets found in {root}")

    tables = {}
    for path in sorted((root / "Tables").rglob("*.wav")):
        name = path.relative_to(root / "Tables").as_posix()
        seen = scan.tables.get(name)
        if meta := seen.most_common(1)[0][0] if seen else _wav_meta(path):
            tables[name] = _meta_dict(meta)

    tree = scan.blank_tree()
    for key in ("fileType", "product", "productVersion", "url", "vendor", "version"):
        tree[key] = header[key]
    identity = {"presetAuthor": "", "presetDescription": "", "presetName": "Init", "tags": []}
    tree.update(deepcopy(identity))
    shared = {key: tree[key] for key in header if key != "hash"}

    # Some presets reach for samples of other folders, with a path that starts with ../
    noises = {name: root / NOISES / name for name in sorted(scan.noises) if (root / NOISES / name).is_file()}
    for path in sorted((root / NOISES).rglob("*")):
        if path.suffix.lower() in NOISE_TYPES:
            noises[path.relative_to(root / NOISES).as_posix()] = path

    return Catalog(
        params=dict(scan.params),
        targets={key: ids.most_common(1)[0][0] for key, ids in scan.targets.items()},
        tables=tables,
        impulses={k: _meta_dict(v.most_common(1)[0][0]) for k, v in scan.impulses.items()},
        fx_types={k: json.loads(v.most_common(1)[0][0]) for k, v in scan.fx.items()},
        blank=Preset(shared, tree),
        noises=noises,
    )
