"""Turn a plain description of a sound into a Serum 2 preset, and back.

A description names modules the way Serum's UI does (osc_a, filter1, env1,
lfo1, macro1, ...) and parameters by their Serum name in snake case.
"""

from __future__ import annotations

import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from . import tables
from .catalog import ENGINES, MIN_VERSION, ROOT, Catalog, Param, fx_name, noise_meta, normalize, snake
from .container import Preset, PresetError, dumps, read

USER_DIR = ROOT / "Presets" / "User" / "AI"
DEFAULT_TABLE = "S2 Tables/Default Shapes.wav"

OSC_SLOTS = {"osc_a": 0, "osc_b": 1, "osc_c": 2, "noise": 3, "sub": 4}

# module -> (name in the tree, scopes searched for a parameter)
MODULES: dict[str, tuple[str, tuple[str, ...]]] = {
    **{name: (f"Oscillator{i}", ("Oscillator", ENGINES[i])) for name, i in OSC_SLOTS.items()},
    **{f"filter{i + 1}": (f"VoiceFilter{i}", ("VoiceFilter",)) for i in range(2)},
    **{f"env{i + 1}": (f"Env{i}", ("Env",)) for i in range(4)},
    **{f"lfo{i + 1}": (f"LFO{i}", ("LFO",)) for i in range(10)},
    **{f"macro{i + 1}": (f"Macro{i}", ("Macro",)) for i in range(8)},
    "global": ("Global0", ("Global",)),
    "voice": ("VoicePanel0", ("VoicePanel",)),
}
MODULE_NAMES = {tree: name for name, (tree, _) in MODULES.items()}

ALIASES = {"cutoff": "freq", "resonance": "reso", "q": "reso", "position": "tablepos", "semi": "pitch"}

# Ids from the parameter notes of github.com/Celian-mrc/serum-mcp (MIT),
# whose author read them off Serum's own matrix.
SOURCES = {
    "mod_wheel": 1,
    **{f"env{i + 1}": 2 + i for i in range(4)},
    **{f"lfo{i + 1}": 6 + i for i in range(10)},
    "velocity": 16,
    "note": 17,
    "aftertouch": 18,
    "random": 21,
    "random2": 22,
    **{f"macro{i + 1}": 25 + i for i in range(8)},
    "pitch_bend": 33,
}
SOURCE_NAMES = {number: name for name, number in SOURCES.items()}

# Serum leaves a parameter out of the file while it sits at its default, and an
# explicit default can still switch a processing stage on.
DEFAULTS: dict[tuple[str, str], float] = {
    ("Oscillator", "unison"): 1.0,
    ("Oscillator", "octave"): 0.0,
    ("Oscillator", "pitch"): 0.0,
    ("Oscillator", "coarsepit"): 0.0,
    ("Oscillator", "fine"): 0.0,
    ("Oscillator", "pan"): 0.0,
    ("VoiceFilter", "wet"): 100.0,
    ("VoiceFilter", "drive"): 0.0,
    ("VoiceFilter", "stereo"): 50.0,
    ("Macro", "value"): 0.0,
    ("FXDistortion", "wet"): 100.0,
    ("FXComp", "wet"): 100.0,
    ("FXFilter", "wet"): 100.0,
}

# Only osc A feeds the filters by default; every other source goes straight to
# the output until its routing says otherwise. Balance runs from -100 (filter 1,
# the default) to 100 (filter 2).
ROUTES: dict[str, dict[str, float | str]] = {
    "filter1": {"kParamRoutingDest": "kRoutingDestFilter"},
    "filter2": {"kParamRoutingDest": "kRoutingDestFilter", "kParamFilterBalance": 100.0},
    "both": {"kParamRoutingDest": "kRoutingDestFilter", "kParamFilterBalance": 0.0},
    "bypass": {"kParamRoutingDest": "kRoutingDestMaster"},
    "direct": {"kParamRoutingDest": "kRoutingDestDirect"},
    "none": {"kParamRoutingDest": "kRoutingDestNone"},
}

# What one utils effect adds with its level at the top; the knob is the square root of the gain.
UTILS_MAX = 12.0
AMPLIFY_MAX = 80.0
BUS_DIRECT = 1.0
# What the volume of sources routed direct does to their level in dB, measured.
DIRECT = (
    (0.02, -18.96), (0.05, -16.01), (0.1, -12.19), (0.2, -7.31), (0.3, -4.16), (0.4, -1.83), (0.5, 0.0), (0.6, 1.53),
    (0.8, 3.95), (1.0, 5.83), (1.4, 8.69), (1.7, 10.36), (2.0, 11.75),
)

# The only tempo divisions whose stored value is known.
LFO_SYNC = {"1/4": None, "1/8": 10.66}


def _coerce(scope: str, param: Param, value: Any) -> float | str | None:
    """The stored form of a value, or None when it is the default."""
    label = f"{scope}.{snake(param.key)}"
    if isinstance(value, str):
        wanted = normalize(value).removeprefix("k")
        for option in param.options:
            if normalize(option).removeprefix("k") == wanted:
                return option
        options = ", ".join(sorted(param.options)) or "it takes a number"
        raise PresetError(f"{label}: no option {value!r}; options: {options}")
    if param.low is None:
        raise PresetError(f"{label} takes one of: {', '.join(sorted(param.options))}")
    if not isinstance(value, (bool, int, float)):
        raise PresetError(f"{label}: expected a number, got {value!r}")
    number = float(value)
    if param.is_flag:
        if number not in (0.0, 1.0):
            raise PresetError(f"{label} is a switch: use true or false")
        return number if number == param.low else None
    if number == DEFAULTS.get((scope, normalize(param.key))):
        return None
    low, high = param.bounds
    if not low <= number <= high:
        raise PresetError(f"{label}: {number:g} is outside {low:g}..{high:g}")
    if param.integral and param.count >= 20 and not number.is_integer():
        raise PresetError(f"{label} takes whole numbers")
    return number


def _params(node: dict[str, Any]) -> dict[str, float | str]:
    if not isinstance(node.get("plainParams"), dict):
        node["plainParams"] = {}
    return node["plainParams"]


def _store(node: dict[str, Any], key: str, value: float | str | None) -> None:
    params = _params(node)
    if value is None:
        params.pop(key, None)
    else:
        params[key] = value
    if not params:
        node["plainParams"] = "default"


def _section(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PresetError(f"{label} must be an object, got {value!r}")
    return dict(value)


class _Builder:
    def __init__(self, catalog: Catalog, preset: Preset) -> None:
        self.catalog = catalog
        self.tree = preset.tree

    def module(self, name: str, settings: dict[str, Any]) -> None:
        if name not in MODULES:
            raise PresetError(f"unknown module {name!r}; modules: {', '.join(MODULES)}, fx, mods")
        tree_name, scopes = MODULES[name]
        node = self.tree[tree_name]
        if name in OSC_SLOTS:
            self._oscillator(name, node, settings)
        elif name.startswith("filter"):
            settings.setdefault("enable", True)
        elif name.startswith("lfo"):
            self._lfo_rate(node, settings)
        elif name.startswith("macro") and "name" in settings:
            node["name"] = str(settings.pop("name"))
        for key, value in settings.items():
            scope, param = self.catalog.param(scopes, ALIASES.get(key, key))
            holder = node
            if scope in ENGINES.values():
                holder = node[f"{scope}{OSC_SLOTS[name]}"]
            _store(holder, param.key, _coerce(scope, param, value))

    def _oscillator(self, name: str, node: dict[str, Any], settings: dict[str, Any]) -> None:
        slot = OSC_SLOTS[name]
        if slot < 3 and "type" in settings:
            raise PresetError(f"{name}: only the wavetable engine can be set up; omit type")
        enabled = settings.pop("enable", True)
        # Osc A is on by default, the others are off.
        _store(node, "kParamEnable", (None if enabled else 0.0) if slot == 0 else float(enabled))
        route = settings.pop("route", None)
        if route is not None:
            if route not in ROUTES:
                raise PresetError(f"{name}.route: use one of {', '.join(ROUTES)}")
            routing = self.tree[f"RoutingSlot{slot}"]
            for key in ("kParamRoutingDest", "kParamFilterBalance"):
                _store(routing, key, ROUTES[route].get(key))
            if slot == 0 and ROUTES[route]["kParamRoutingDest"] == "kRoutingDestFilter":
                _store(routing, "kParamRoutingDest", None)
        table, recording = settings.pop("wavetable", None), settings.pop("wavetable_from", None)
        if settings.pop("wavetable_inside", None) and "embeddedWTData" not in node.get(f"WTOsc{slot}", {}):
            raise PresetError(f"{name}: a wavetable stored inside a preset cannot be named; take that preset as the base")
        if name == "noise" and (sample := settings.pop("sample", None)) is not None:
            if "noisetype" in map(normalize, settings):
                raise PresetError("noise takes a sample or a noise_type, not both")
            path = self._file(sample, self.catalog.noises, "noise sample")
            engine = node["NoiseOsc3"]
            engine.pop("sampleFromAudioInput", None)
            engine.update(noise_meta(self.catalog.noises[path]), relativePathToNoiseSample=path)
            # A generated noise would be played instead.
            _store(engine, "kParamNoiseType", None)
        if ENGINES[slot] != "WTOsc":
            if table is not None or recording is not None:
                raise PresetError(f"{name} has no wavetable")
            return
        engine = node[f"WTOsc{slot}"]
        if recording is not None:
            if table is not None:
                raise PresetError(f"{name} takes wavetable or wavetable_from, not both")
            for stale in ("relativePathToWT", "numFrames", "sampleRate", "numChannels"):
                engine.pop(stale, None)
            engine.update(tables.from_recording(recording))
            engine.setdefault("flex", {})
            _store(node, "kParamType", None)
            return
        if table is None and ("relativePathToWT" in engine or "embeddedWTData" in engine):
            return
        path = self._file(table or DEFAULT_TABLE, self.catalog.tables, "wavetable")
        for stale in ("embeddedWTData", "interpolateAfterLoad", "tableDisplayName"):
            engine.pop(stale, None)
        engine.update(self.catalog.tables[path], relativePathToWT=path)
        engine.setdefault("flex", {})
        if table is not None:
            _store(node, "kParamType", None)

    def _lfo_rate(self, node: dict[str, Any], settings: dict[str, Any]) -> None:
        if "rate_hz" in settings and "sync" in settings:
            raise PresetError("an LFO takes rate_hz or sync, not both")
        if "rate_hz" in settings:
            settings["rate"] = settings.pop("rate_hz")
            _store(node, "kParamBeatSync", 0.0)
        elif "sync" in settings:
            division = settings.pop("sync")
            if division not in LFO_SYNC:
                raise PresetError(f"LFO sync supports {', '.join(LFO_SYNC)}; use rate_hz otherwise")
            _store(node, "kParamBeatSync", None)
            _store(node, "kParamRate", LFO_SYNC[division])

    @staticmethod
    def _file(name: str, known: dict[str, Any], kind: str) -> str:
        stem = name.lower().rsplit(".", 1)[0]
        hits = [p for p in known if p.lower().rsplit(".", 1)[0] == stem]
        hits = hits or [p for p in known if Path(p).stem.lower() == stem]
        if len(hits) != 1:
            near = hits or [p for p in known if stem in p.lower()]
            raise PresetError(
                f"{'ambiguous' if hits else 'unknown'} {kind} {name!r}; "
                f"close: {', '.join(near[:12]) or 'none'}"
            )
        return hits[0]

    def effects(self, units: list[dict[str, Any]]) -> None:
        chain = []
        for position, raw in enumerate(units, 1):
            settings = _section(raw, f"fx{position}")
            # Not "type": reverbs and filters have a parameter of that name.
            wanted = normalize(str(settings.pop("effect", ""))).removeprefix("fx")
            kinds = {normalize(k).removeprefix("fx"): k for k in self.catalog.fx_types}
            if wanted not in kinds:
                raise PresetError(f"fx{position}: unknown effect; effects: {', '.join(sorted(kinds))}")
            kind = kinds[wanted]
            unit = deepcopy(self.catalog.fx_types[kind])
            unit[kind]["plainParams"] = "default"
            if kind == "FXConv" and "impulse" in settings:
                path = self._file(settings.pop("impulse"), self.catalog.impulses, "impulse")
                unit[kind].update(self.catalog.impulses[path], relativePathToIR=path)
            for key, value in settings.items():
                scope, param = self.catalog.param((kind,), ALIASES.get(key, key))
                _store(unit[kind], param.key, _coerce(scope, param, value))
            chain.append(unit)
        self.tree["FXRack0"]["FX"] = chain

    def modulations(self, routes: list[dict[str, Any]]) -> None:
        free = [f"ModSlot{i}" for i in range(64) if "source" not in self.tree[f"ModSlot{i}"]]
        if len(routes) > len(free):
            raise PresetError(f"only {len(free)} modulation slots are free")
        for slot, raw in zip(free, routes, strict=False):
            route = _section(raw, "modulation")
            node = {
                "source": [self._source(route.pop("from", None)), self._via(route.pop("via", None))],
                **self._target(route.pop("to", None)),
                "plainParams": "default",
            }
            if "amount" not in route:
                raise PresetError("a modulation needs an amount (-100..100)")
            for key, value in route.items():
                scope, param = self.catalog.param(("ModSlot",), key)
                _store(node, param.key, _coerce(scope, param, value))
            self.tree[slot] = node

    @staticmethod
    def _source(name: Any) -> int:
        if name not in SOURCES:
            raise PresetError(f"unknown modulation source {name!r}; sources: {', '.join(SOURCES)}")
        return SOURCES[name]

    def _via(self, name: Any) -> int:
        return 0 if name is None else self._source(name)

    def _target(self, name: Any) -> dict[str, Any]:
        module, _, key = str(name).partition(".")
        if module.startswith("macro") and not key:
            key = "value"
        if match := re.fullmatch(r"fx(\d+)", module):
            index = int(match[1]) - 1
            chain = self.tree["FXRack0"]["FX"]
            if not 0 <= index < len(chain):
                raise PresetError(f"{name}: the chain has {len(chain)} effects")
            scopes: tuple[str, ...] = (fx_name(chain[index]),)
        elif module in MODULES:
            tree_name, scopes = MODULES[module]
            index = int(re.sub(r"\D", "", tree_name))
        else:
            raise PresetError(f"unknown modulation target {name!r}; use module.parameter")
        wanted = normalize(ALIASES.get(key, key))
        for scope in scopes:
            if target := self.catalog.targets.get((scope, wanted)):
                return {
                    "destModuleTypeString": scope,
                    "destModuleID": index,
                    "destModuleParamName": target[0],
                    "destModuleParamID": target[1],
                }
        options = sorted(f"{module}.{p}" for s, p in self.catalog.targets if s in scopes)
        raise PresetError(f"cannot modulate {name!r}; targets: {', '.join(options)}")


def build(catalog: Catalog, sound: dict[str, Any], base: Preset | None = None) -> Preset:
    """Apply a description to a base preset (a blank one by default)."""
    preset = deepcopy(base or catalog.blank)
    if preset.header["version"] < MIN_VERSION:
        raise PresetError("this base preset is too old to edit safely; re-save it in Serum first")
    sound = _section(sound, "sound")
    effects, routes = sound.pop("fx", None), sound.pop("mods", None)
    builder = _Builder(catalog, preset)
    if base is None:
        sound.setdefault("osc_a", {"enable": False})
    name = ""
    try:
        for name, settings in sound.items():
            builder.module(name, _section(settings, name))
        if effects is not None:
            name = "fx"
            builder.effects(effects)
        if routes is not None:
            name = "mods"
            builder.modulations(routes)
    except PresetError:
        raise
    except (TypeError, ValueError, AttributeError, KeyError) as exc:
        raise PresetError(f"{name} has a value of the wrong kind: {exc}") from exc
    return preset


def amplify(catalog: Catalog, preset: Preset, db: float) -> None:
    """Make a preset louder or quieter at the end of its effect chain.

    At the end, because modulations address effects by their position. Sources, filters and buses
    routed direct pass the effects by and have a volume of their own.
    """
    if not abs(db) <= AMPLIFY_MAX:
        raise PresetError(f"{db:g} dB cannot be added; the sound itself is far too quiet or too loud")
    tree = preset.tree
    routed = {**{f"Oscillator{slot}": slot for slot in OSC_SLOTS.values()}, "VoiceFilter0": 5, "VoiceFilter1": 6}
    general = _readable(tree["Global0"])
    direct = any(
        _route(tree.get(f"RoutingSlot{slot}", {}), slot) == "direct"
        and _readable(tree[name]).get("enable", float(slot == 0))
        for name, slot in routed.items()
    ) or BUS_DIRECT in (general.get("fx_bus1_dest"), general.get("fx_bus2_dest"))
    if direct and abs(db) > 0.05:
        volumes, levels = zip(*DIRECT)
        wanted = float(np.interp(general.get("direct_vol", 0.5), volumes, levels)) + db
        if not levels[0] <= wanted <= levels[-1]:
            raise PresetError(f"sources routed direct cannot be changed by {db:.1f} dB; route them to bypass instead")
        _store(tree["Global0"], "kParamDirectVol", float(np.interp(wanted, levels, volumes)))
    rack = tree["FXRack0"]
    rack["FX"] = list(rack["FX"] or [])
    while abs(db) > 0.05:
        step = max(-40.0, min(UTILS_MAX, db))
        unit = deepcopy(catalog.fx_types["FXUtils"])
        unit["FXUtils"]["plainParams"] = "default"
        _store(unit["FXUtils"], catalog.param(("FXUtils",), "level_out")[1].key, 0.5 * 10 ** (step / 40))
        rack["FX"].append(unit)
        db -= step


def rename(preset: Preset, name: str, description: str, tags: list[str], author: str = "AI") -> None:
    identity = {
        "presetName": name,
        "presetDescription": description,
        "presetAuthor": author,
        "tags": tags,
    }
    preset.header.update(identity)
    preset.tree.update(deepcopy(identity))


def save(preset: Preset, overwrite: bool = False, folder: Path = USER_DIR) -> Path:
    name = preset.header["presetName"]
    if not re.fullmatch(r"[^/:\\\x00-\x1f.][^/:\\\x00-\x1f]{0,99}", name):
        raise PresetError(f"{name!r} cannot be used as a file name")
    path = folder / f"{name}.SerumPreset"
    data = dumps(preset)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / f".{name}.{os.getpid()}.tmp"
    temporary.write_bytes(data)
    try:
        read(temporary)
        if overwrite:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    except FileExistsError:
        raise PresetError(f"{path.name} already exists; pass overwrite=true to replace it") from None
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _readable(node: Any) -> dict[str, Any]:
    params = node.get("plainParams") if isinstance(node, dict) else None
    if not isinstance(params, dict):
        return {}
    return {
        snake(key): round(value, 4) if isinstance(value, float) else value
        for key, value in params.items()
    }


def describe(preset: Preset) -> dict[str, Any]:
    """The audible part of a preset, in the vocabulary build() accepts."""
    tree = preset.tree
    sound: dict[str, Any] = {}
    for name, (tree_name, _) in MODULES.items():
        node = tree[tree_name]
        settings = _readable(node)
        if name in OSC_SLOTS:
            slot = OSC_SLOTS[name]
            if settings.pop("enable", float(slot == 0)) == 0:
                continue
            engine = node.get(f"{ENGINES[slot]}{slot}", {})
            settings.update(_readable(engine))
            if "type" not in settings and (path := engine.get("relativePathToWT")):
                settings["wavetable"] = path.lstrip("/")
            if "type" not in settings and (data := engine.get("embeddedWTData")):
                settings["wavetable_inside"] = f"{engine.get('tableDisplayName', '')}, {len(data) // tables.FRAME} frames"
            if "noisetype" not in map(normalize, settings) and (path := engine.get("relativePathToNoiseSample")):
                settings["sample"] = path.lstrip("/")
            settings["route"] = _route(tree.get(f"RoutingSlot{slot}", {}), slot)
        elif name.startswith("filter"):
            if settings.pop("enable", 0.0) == 0:
                continue
        elif name.startswith("macro") and node.get("name"):
            settings["name"] = node["name"]
        if settings:
            sound[name] = settings
    sound["fx"] = [
        {"effect": normalize(fx_name(u)).removeprefix("fx"), **_readable(u[fx_name(u)])}
        for u in tree["FXRack0"]["FX"] or []
    ]
    sound["mods"] = [_readable_route(v) for k, v in tree.items() if k.startswith("ModSlot") and "source" in v]
    return sound


def _route(node: dict[str, Any], slot: int) -> str:
    params = node.get("plainParams")
    params = params if isinstance(params, dict) else {}
    default = "kRoutingDestFilter" if slot == 0 else "kRoutingDestMaster"
    destination = params.get("kParamRoutingDest", default)
    if destination != "kRoutingDestFilter":
        return next(k for k, v in ROUTES.items() if v["kParamRoutingDest"] == destination)
    balance = params.get("kParamFilterBalance", -100.0)
    return "filter1" if balance < -50 else "filter2" if balance > 50 else "both"


def _readable_route(node: dict[str, Any]) -> dict[str, Any]:
    source, via = node["source"]
    scope, index = node.get("destModuleTypeString", "?"), node.get("destModuleID", 0)
    if scope.startswith("FX"):
        module = f"fx{index % 100 + 1}" if index < 100 else f"rack{index // 100 + 1}.fx{index % 100 + 1}"
    else:
        tree_name = "Oscillator" if scope in ENGINES.values() else scope
        module = MODULE_NAMES.get(f"{tree_name}{index}", f"{scope}{index}")
    route = {
        "from": SOURCE_NAMES.get(source, f"source#{source}"),
        "to": f"{module}.{snake(node.get('destModuleParamName', '?'))}",
        **_readable(node),
    }
    if via:
        route["via"] = SOURCE_NAMES.get(via, f"source#{via}")
    return route
