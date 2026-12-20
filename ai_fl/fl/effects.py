"""The states of FL's own effects, for project files.

A state is a row of numbers without names. effects.json tells which number belongs to which knob and
what the knob shows along its way. learn.py reads that out of the installed FL.
"""

from __future__ import annotations

import difflib
import json
import struct
from functools import cache
from pathlib import Path
from typing import Any

from .bridge import FLError
from .knobs import Scale

TABLE = Path(__file__).with_name("effects.json")
STATE = 213
# Where an effect keeps which of the mixer tracks that send to it is its sidechain: 1 is the first. No knob shows it.
SIDECHAIN = {"Fruity Limiter": 164, "Fruity Compressor": 32}

# Name, format of the number, where it lies, its values at both ends of the knob, number of its scale in the table,
# what it shows in a new effect; and if a switch makes it show lengths in steps: that switch's name and another scale.
Knob = list[Any]


@cache
def table() -> dict[str, Any]:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def events(data: bytes) -> dict[int, bytes]:
    """The events of a preset file (.fst) by their ids."""
    found, position = {}, data.index(b"FLdt") + 8
    while position < len(data):
        kind = data[position]
        position += 1
        size = 1 << (kind >> 6)
        if kind >= 192:
            size = shift = 0
            while True:
                byte = data[position]
                position += 1
                size |= (byte & 127) << shift
                shift += 7
                if byte < 128:
                    break
        found[kind] = data[position : position + size]
        position += size
    return found


def _pick(wanted: str, names: list[str], what: str) -> str:
    """Part of a name will do if it fits only one. Upper and lower case matter only between names that differ in nothing else."""
    plain = str(wanted).strip().lower()
    hits = (
        [name for name in names if name == wanted]
        or [name for name in names if name.lower() == plain]
        or [name for name in names if plain in name.lower()]
    )
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise FLError(f"{wanted!r} fits several: {', '.join(hits[:15])}. Give the full name of the {what}")
    close = difflib.get_close_matches(str(wanted), names, 5, 0.4) or names[:15]
    raise FLError(f"there is no {what} {wanted!r}" + (f"; there is {', '.join(close)}" if close else ", nor any other"))


def names() -> list[str]:
    return list(table()["effects"])


def plugin(name: str) -> str:
    """The name as FL writes it."""
    return _pick(name, names(), "effect")


def _folder(name: str) -> Path | None:
    # render.py needs flp.py, which needs this file.
    from .render import executable

    root = executable().parents[1] / "Resources/FL/Data/Patches/Plugin presets/Effects"
    entries = root.iterdir() if root.is_dir() else ()
    return next((entry for entry in entries if entry.name.lower() == name.lower()), None)


def presets(name: str) -> dict[str, Path]:
    """The presets that come with FL, by name. Takes the effect's full name, as learn.py has no table yet."""
    folder = _folder(name)
    return {file.stem: file for file in sorted(folder.rglob("*.fst"))} if folder else {}


def _scale(name: str, knob: Knob, synced: bool = False) -> Scale:
    return Scale(name, [(place, text) for place, text in table()["scales"][knob[8 if synced else 5]]])


def _range(scale: Scale) -> list[str] | str:
    texts = list(dict.fromkeys(text for _, text in scale.points))
    if not any(texts):
        return "nothing; set it by position 0..1"
    return texts if len(texts) <= 10 else [texts[0], "..", texts[-1]]


def describe(name: str, query: str = "") -> dict[str, Any]:
    """The knobs of an effect: what each shows at first, and from where to where it goes."""
    name = plugin(name)
    known = table()["effects"][name]
    state, words, rows = bytes.fromhex(known["state"]), query.lower().split(), []
    for knob in known["knobs"]:
        if not all(word in knob[0].lower() for word in words):
            continue
        default = knob[6] or round(_position(state, knob), 3)
        row = {"name": knob[0], "default": default, "shows": _range(_scale(name, knob))}
        if len(knob) > 7:
            row[f"shows with {knob[7]} on"] = _range(_scale(name, knob, True))
        rows.append(row)
    try:
        files = list(presets(name))
    except FLError:
        # Without FL on this Mac.
        files = []
    return {"effect": name, "knobs": rows, "presets": files}


def _position(state: bytes, knob: Knob) -> float:
    _, form, at, low, high, *_ = knob
    return (struct.unpack_from("<" + form, state, at)[0] - low) / (high - low)


def state(name: str, settings: dict[str, float | str] | None = None, preset: str | None = None) -> bytes:
    """What the project stores for an effect with these knobs: a position 0..1 or the text it should show."""
    name = plugin(name)
    known = table()["effects"][name]
    data = bytearray.fromhex(known["state"])
    if preset is not None:
        files = presets(name)
        chosen = files[_pick(preset, list(files), f"preset of {name}")]
        data = bytearray(events(chosen.read_bytes())[STATE])
        if settings and len(data) not in known["sizes"]:
            raise FLError(
                f"{name}: the preset {chosen.stem!r} is stored in an older form, whose knobs are not known. "
                "Use it without settings, or give settings without a preset"
            )
    if settings is not None and not isinstance(settings, dict):
        raise FLError(f"the settings of {name} are an object like {{\"{known['knobs'][0][0]}\": 0.5}}, not {settings!r}")
    by_name = {knob[0]: knob for knob in known["knobs"]}
    asked = {_pick(wanted, list(by_name), f"knob of {name}"): value for wanted, value in (settings or {}).items()}
    # The switches that decide what other knobs show come first.
    for knob_name, value in sorted(asked.items(), key=lambda item: len(by_name[item[0]])):
        knob = by_name[knob_name]
        if isinstance(value, str):
            place = _place(name, knob, value, data, by_name)
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise FLError(f"{name}: {knob_name} takes a position 0..1 or a text like '-6 dB', not {value!r}")
        else:
            place = float(value)
        _, form, at, low, high, *_ = knob
        number = low + (high - low) * place
        struct.pack_into("<" + form, data, at, number if form == "f" else round(number))
    return bytes(data)


def _place(name: str, knob: Knob, text: str, data: bytes, by_name: dict[str, Knob]) -> float:
    label = f"{name}: {knob[0]}"
    if len(knob) <= 7:
        return _scale(label, knob).position(text)
    synced = _position(data, by_name[knob[7]]) > 0.5
    try:
        return _scale(label, knob, synced).position(text)
    except FLError as exc:
        raise FLError(f"{exc}. That is with {knob[7]} {'on' if synced else 'off'}") from exc


def sidechain(name: str, data: bytes) -> int | None:
    """Which of the mixer tracks that send to it the effect listens to, 1 being the first; 0 for none, None if not known."""
    if name not in SIDECHAIN or len(data) < SIDECHAIN[name] + 4:
        return None
    return struct.unpack_from("<I", data, SIDECHAIN[name])[0]


def with_sidechain(name: str, data: bytes, source: int) -> bytes:
    if name not in SIDECHAIN:
        raise FLError(f"{name} cannot take a sidechain here; {' and '.join(SIDECHAIN)} can")
    if sidechain(name, data) is None:
        raise FLError(f"the presets of {name} are stored in an older form without a sidechain; give settings instead")
    at = SIDECHAIN[name]
    return data[:at] + struct.pack("<I", source) + data[at + 4 :]
