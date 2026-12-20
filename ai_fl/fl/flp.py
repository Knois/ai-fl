"""Reads FL Studio project files and writes new ones.

FL's API cannot load a preset into Serum, place a clip or save, but a project file holds all of
it. The format is undocumented: docs/fl-studio.md tells what was found. So nothing is made from
scratch here. A base saved by the installed FL gives the mixer and one Serum, one automation clip
and one link, and the new ones are copies of those with other contents.
"""

from __future__ import annotations

import re
import struct
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .. import mix
from ..serum import build, catalog
from ..serum.container import Preset, PresetError, pack, unpack
from ..serum.render import processor_tree
from .bridge import FLError
from .notes import pitch

BASE = Path(__file__).with_name("base.flp")

Event = tuple[int, bytes]

# Values of events below 64 have one byte, below 128 two, below 192 four, the rest a length in front.
CHANNEL_ON, TRACK_FLAG = 0, 43
CHANNEL, PATTERN, SLOT_END, ARRANGEMENT, INSERT = 64, 65, 98, 99, 104
COLOR, CUT_GROUP, PATTERN_COLOR, PATTERN_LENGTH = 128, 132, 150, 164
PATTERN_NAME, KIND, NAME, PLUGIN, LEVELS, NOTES = 193, 201, 203, 213, 219, 224
LINK_TARGET, LINK, PLAYLIST, CURVE, HEAD_END, TRACK, TRACK_NAME, PROJECT_PART = 226, 227, 233, 234, 237, 238, 239, 252

CLIPPER = "Fruity Soft Clipper"
# Chunks of the wrapper: the VST3 class id, which no renaming in FL changes, and the state.
SERUM_ID, SERUM_STATE = b"XESVsfsPerum 2\0\0", 53
PLUGIN_ID = 52
# Where the state of a VST3's audio half starts in that chunk, as a length and the data.
PROCESSOR = 84

BEATS = 4
MAX_TRACK = 500
MAX_INSERT = 125
MAX_NOTES = 20_000
PATTERN_CLIP = 20480
MACRO_1 = 440
DEFAULT_COLOR = 0x565148

# A channel's volume is such a knob too; unchanged, it still adds 3 dB to its plugin's output.
FADER_FULL, FADER_GAIN = 12800, 3.01
# Beyond this the rest is done inside Serum, so that the faders stay where they can be moved both ways.
FADER_RANGE = (-20.0, 2.0)

OLD_BASE = "save it once with FL Studio 26 and try again"


def _u16(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}H", *values)


def _u32(value: int) -> bytes:
    return struct.pack("<I", value & 0xFFFFFFFF)


def _text(value: str) -> bytes:
    return (value + "\0").encode("utf-16le")


def _words(value: bytes) -> str:
    return value.decode("utf-16le", "replace").rstrip("\0")


@dataclass
class File:
    """A project as FL stores it. raw is the part FL 26 writes in a form of its own."""

    header: bytes
    raw: bytes
    events: list[Event]

    @classmethod
    def load(cls, path: Path) -> File:
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise FLError(f"cannot read {path}: {exc}") from exc
        if data[:4] != b"FLhd" or data[14:18] != b"FLdt":
            raise FLError(f"{path.name} is not an FL Studio project")
        start = 22
        version = re.match(rb"\xc7.(\d+)\.", data[start : start + 12], re.DOTALL)
        place = data.find(bytes([HEAD_END, 16]), start, start + 2000)
        if not version or int(version[1]) < 26 or place < 0:
            raise FLError(f"{path.name} was saved by an older FL Studio; {OLD_BASE}")
        events, position = [], place
        try:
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
                events.append((kind, data[position : position + size]))
                position += size
        except IndexError:
            position = -1
        if position != len(data):
            raise FLError(f"{path.name} is damaged or of a format this tool does not know")
        return cls(data[8:14], data[start:place], events)

    def dump(self) -> bytes:
        body = bytearray(self.raw)
        for kind, value in self.events:
            body.append(kind)
            if kind >= 192:
                size = len(value)
                while size > 127:
                    body.append(size & 127 | 128)
                    size >>= 7
                body.append(size)
            body += value
        return b"FLhd" + _u32(6) + self.header + b"FLdt" + _u32(len(body)) + bytes(body)

    def save(self, path: Path) -> None:
        """Into a new file only."""
        try:
            with path.open("xb") as file:
                file.write(self.dump())
        except FileExistsError:
            raise FLError(f"{path} already exists; choose another name, project files are never replaced") from None
        except OSError as exc:
            raise FLError(f"cannot write {path}: {exc}") from exc


def _get(block: list[Event], kind: int) -> bytes | None:
    return next((value for event, value in block if event == kind), None)


def _put(block: list[Event], kind: int, value: bytes) -> None:
    place = next((i for i, (event, _) in enumerate(block) if event == kind), None)
    if place is None:
        raise FLError(f"a channel of the base project has no event {kind}; {OLD_BASE}")
    block[place] = (kind, value)


def _chunks(wrapper: bytes) -> list[tuple[int, bytes]]:
    """The contents of FL's wrapper around a plugin, after its 4 leading bytes."""
    result, position = [], 4
    while position + 12 <= len(wrapper):
        kind, size = struct.unpack_from("<IQ", wrapper, position)
        result.append((kind, wrapper[position + 12 : position + 12 + size]))
        position += 12 + size
    return result


def _is_serum(block: list[Event]) -> bool:
    wrapper = _get(block, PLUGIN)
    return bool(wrapper) and (PLUGIN_ID, SERUM_ID) in _chunks(wrapper)


@dataclass
class Parts:
    """A project taken apart into what can be exchanged."""

    lead: list[Event]
    links: list[Event]
    channels: list[list[Event]]
    project: list[Event]
    rest: list[Event]
    patterns: list[Event] = field(default_factory=list)
    pattern_names: list[Event] = field(default_factory=list)

    @classmethod
    def of(cls, file: File) -> Parts:
        events = file.events
        starts = [i for i, (kind, _) in enumerate(events) if kind == CHANNEL]
        end = next((i for i, (kind, _) in enumerate(events) if kind == ARRANGEMENT), None)
        if not starts or end is None or end < starts[-1]:
            raise FLError(f"the base project has no channels or no Playlist; {OLD_BASE}")
        before = events[: starts[0]]
        links = [event for event in before if event[0] in (LINK_TARGET, LINK)]
        first_pattern = next((i for i, (kind, _) in enumerate(before) if kind == PATTERN), len(before))
        lead = [event for event in before[:first_pattern] if event[0] not in (LINK_TARGET, LINK)]
        blocks = [events[a:b] for a, b in zip(starts, [*starts[1:], end])]
        # Names of patterns and settings of the project follow the first channel without a mark of their own.
        first = blocks[0]
        project = next((i for i, (kind, _) in enumerate(first) if kind == PROJECT_PART), None)
        if project is None:
            raise FLError(f"the base project is arranged in an unknown way; {OLD_BASE}")
        own = next((i for i, (kind, _) in enumerate(first) if kind == PATTERN), project)
        blocks[0] = first[:own]
        return cls(lead, links, blocks, first[project:], events[end:])

    def join(self, file: File) -> File:
        events = [*self.lead, *self.patterns, *self.links]
        for number, block in enumerate(self.channels):
            events += block
            if number == 0:
                events += [*self.pattern_names, *self.project]
        header = file.header[:2] + _u16(len(self.channels)) + file.header[4:]
        return File(header, file.raw, [*events, *self.rest])


def _with_tempo(raw: bytes, tempo: float) -> bytes:
    """Also switches from pattern to song mode, which decides what a render plays."""
    if not 10 <= tempo <= 522:
        raise FLError("the tempo must be between 10 and 522 BPM")
    found = re.findall(rb"\x9c....\x43\x01\x00\x09[\x00\x01]", raw, re.DOTALL)
    if len(found) != 1:
        raise FLError(f"the base project does not show its tempo; {OLD_BASE}")
    return raw.replace(found[0], b"\x9c" + _u32(round(tempo * 1000)) + b"\x43\x01\x00\x09\x01")


def _serum_state(template: bytes, preset: Preset) -> bytes:
    """Chunk 53 of the wrapper: both halves of the plugin's state, then its parameter list."""
    tree = processor_tree(preset)
    header = {key: tree[key] for key in ("component", "product", "productVersion", "url", "vendor", "version")}
    processor = pack(header, tree)
    (size,) = struct.unpack_from("<Q", template, PROCESSOR)
    rest = template[PROCESSOR + 8 + size :]
    kind, size = struct.unpack_from("<IQ", rest)
    header, controller = unpack(rest[12 : 12 + size])
    for key in ("presetName", "presetAuthor", "presetDescription"):
        header[key] = controller[key] = preset.header[key]
    for key, module in preset.tree.items():
        if key.startswith("Macro") and isinstance(module, dict) and module.get("name"):
            controller.setdefault(key, {})["name"] = module["name"]
    header.pop("hash", None)
    editor = pack(header, controller)
    return (
        template[:PROCESSOR] + struct.pack("<Q", len(processor)) + processor
        + struct.pack("<IQ", kind, len(editor)) + editor + rest[12 + size :]
    )


def _color(value: Any) -> int:
    if value is None:
        return DEFAULT_COLOR
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(value)):
        raise FLError(f"a color looks like #B33C4D, not {value!r}")
    red, green, blue = bytes.fromhex(value[1:])
    return red | green << 8 | blue << 16


def _fader(db: float) -> int:
    return round(FADER_FULL * mix.knob(db - FADER_GAIN))


def fader_db(place: int) -> float:
    return float(np.interp(place / FADER_FULL, *zip(*mix.KNOB))) + FADER_GAIN


def _serum_channel(template: list[Event], index: int, wanted: dict[str, Any]) -> list[Event]:
    insert = int(wanted.get("insert", 0))
    if not 0 <= insert <= MAX_INSERT:
        raise FLError(f"channel {wanted['name']!r}: mixer inserts go from 0 (master) to {MAX_INSERT}")
    preset, db = deepcopy(wanted["preset"]), float(wanted.get("volume_db", 0.0))
    on_fader = min(max(db, FADER_RANGE[0]), FADER_RANGE[1])
    try:
        build.amplify(catalog.load(), preset, db - on_fader)
        block = deepcopy(template)
        wrapper = _get(block, PLUGIN) or b""
        chunks = [(k, _serum_state(v, preset) if k == SERUM_STATE else v) for k, v in _chunks(wrapper)]
    except PresetError as exc:
        raise FLError(f"channel {wanted['name']!r}: {exc}") from exc
    _put(block, PLUGIN, wrapper[:4] + b"".join(struct.pack("<IQ", k, len(v)) + v for k, v in chunks))
    _put(block, CHANNEL, _u16(index))
    _put(block, NAME, _text(wanted["name"]))
    _put(block, COLOR, _u32(_color(wanted.get("color"))))
    _put(block, INSERT, _u16(insert))
    # Copies share the original's cut group, and notes of one would stop those of the others.
    _put(block, CUT_GROUP, _u32(0))
    levels = _get(block, LEVELS) or b""
    _put(block, LEVELS, levels[:4] + _u32(_fader(on_fader)) + levels[8:])
    return block


def _with_points(block: list[Event], points: list[tuple[float, float]]) -> None:
    """Points as (beat, value 0..1), the first at beat 0."""
    curve = _get(block, CURVE) or b""
    (count,) = struct.unpack_from("<I", curve, 17)
    # The kind of line between points; the first point has none.
    (shape,) = struct.unpack_from("<I", curve, 21 + 24 + 20)
    body, last = b"", 0.0
    for number, (beat, value) in enumerate(points):
        body += struct.pack("<ddfI", beat - last, value, 0.0, shape if number else 0)
        last = beat
    _put(block, CURVE, curve[:17] + _u32(len(points)) + body + curve[21 + 24 * count :])


def _rows(name: str, notes: list[Any], channel: int, beats: float, ppq: int) -> list[tuple[int, int, bytes]]:
    result = []
    for note in notes:
        try:
            key, start, length = pitch(note[0]), float(note[1]), float(note[2])
            velocity = float(note[3]) if len(note) > 3 else 0.8
        except (TypeError, ValueError, IndexError) as exc:
            raise FLError(f"pattern {name!r}: a note is [pitch, start, length, velocity], got {note!r}") from exc
        if not (0 <= start < beats and length > 0 and 0 < velocity <= 1):
            raise FLError(f"pattern {name!r}: the note {note!r} does not lie within its {beats:g} beats")
        length = min(length, beats - start)
        row = struct.pack(
            "<IHHIHHBBBBBBBB", round(start * ppq), 0x4000, channel, max(1, round(length * ppq)), key, 0,
            120, 0, 64, 0, 64, round(velocity * 128), 128, 128,
        )
        result.append((round(start * ppq), key, row))
    return result


def _clip(number: int, start: int, item: int, length: int, track: int, offset: int | None) -> bytes:
    """One Playlist clip; offset is where in its pattern it begins, None for automation."""
    window = bytes.fromhex("000080bf") * 2 if offset is None else struct.pack("<ii", offset, offset + length)
    return (
        struct.pack("<IHHIHHHH", start, PATTERN_CLIP, item, length, MAX_TRACK - track, 0, 120, 64)
        + bytes.fromhex("40648080") + window + _u32(number) + bytes(16) + struct.pack("<f", 1) + bytes(12)
        + bytes.fromhex("0000f03f00000000ffffffff") + bytes(8)
    )


def _slots(rest: list[Event]) -> list[tuple[int, int]]:
    """The ten effect slots of the master, as ranges of events that end with their mark."""
    marks = [i for i, (kind, _) in enumerate(rest) if kind == SLOT_END][:10]
    if not marks:
        raise FLError(f"the base project has no mixer; {OLD_BASE}")
    # Settings of the insert itself come before the effect in the first slot.
    first = next((i for i in range(marks[0]) if rest[i][0] == KIND), marks[0])
    return list(zip([first, *(mark + 1 for mark in marks)], marks))


def _without_master_effects(rest: list[Event]) -> list[Event]:
    gone = {i for begin, end in _slots(rest) for i in range(begin, end)}
    return [event for i, event in enumerate(rest) if i not in gone]


def _without_clipper(rest: list[Event]) -> tuple[list[Event], list[Event]]:
    """The events without the master's Soft Clipper, and that effect's own."""
    for begin, end in _slots(rest):
        if begin < end and _words(rest[begin][1]) == CLIPPER:
            return rest[:begin] + rest[end:], rest[begin:end]
    return rest, []


def _with_clipper(rest: list[Event], threshold: float, output_db: float) -> list[Event]:
    """Put the clipper into the last free slot of the master, behind what the base has there."""
    if not (0.05 <= threshold <= 1 and -26 <= output_db <= 5.5):
        raise FLError("the master clipper takes a threshold of 0.05 to 1 and an output_db of -26 to 5.5")
    effect = _without_clipper(Parts.of(File.load(BASE)).rest)[1]
    state = struct.pack("<II", *mix.clipper_settings(threshold, output_db))
    free = None
    for begin, end in reversed(_slots(rest)):
        if begin < end:
            break
        free = end
    if free is None:
        raise FLError("the last effect slot of the base project's master is taken")
    return rest[:free] + [(kind, state if kind == PLUGIN else value) for kind, value in effect] + rest[free:]


def _named_tracks(rest: list[Event], names: dict[int, str]) -> list[Event]:
    result, number = [], 0
    for kind, value in rest:
        if kind == TRACK:
            (number,) = struct.unpack_from("<I", value)
        elif kind == TRACK_NAME and number in names:
            continue
        result.append((kind, value))
        if kind == TRACK_FLAG and number in names:
            result.append((TRACK_NAME, _text(names[number])))
    return result


def _place(what: str, clip: dict[str, Any]) -> tuple[int, int]:
    """Track and number of repeats."""
    track, times = int(clip.get("track", 0)), int(clip.get("times", 1))
    if not 1 <= track <= MAX_TRACK or not 1 <= times <= 1000:
        raise FLError(f"{what}: give a Playlist track from 1 to {MAX_TRACK} and 1 to 1000 times")
    return track, times


def write(
    output: Path,
    tempo: float,
    channels: list[dict[str, Any]],
    patterns: list[dict[str, Any]],
    clips: list[dict[str, Any]],
    automation: list[dict[str, Any]] | None = None,
    tracks: dict[int, str] | None = None,
    master: dict[str, float] | None = None,
    base: Path | None = None,
) -> dict[str, Any]:
    """Make a project of Serum channels. Each channel brings its sound as a Preset; bars count from 1."""
    output = output.expanduser()
    if output.suffix.lower() != ".flp":
        raise FLError("the project's file name must end in .flp")
    if output.exists():
        raise FLError(f"{output} already exists; choose another name, project files are never replaced")
    file = File.load((base or BASE).expanduser())
    (ppq,) = struct.unpack_from("<H", file.header, 4)
    bar = ppq * BEATS
    parts = Parts.of(file)
    file.raw = _with_tempo(file.raw, tempo)

    place = next((i for i, block in enumerate(parts.channels) if _is_serum(block)), None)
    curve_block = next((block for block in parts.channels if _get(block, CURVE)), None)
    link = next((value for kind, value in parts.links if kind == LINK), None)
    if place is None or curve_block is None or link is None:
        raise FLError(
            "the base project needs a Serum 2, and an automation clip that is linked to something: "
            "new channels and clips are copies of those"
        )
    template, curve_block = deepcopy(parts.channels[place]), deepcopy(curve_block)
    if not channels:
        raise FLError("a project needs at least one channel")
    numbers: dict[str, int] = {}
    for wanted in channels:
        # The first one takes the place of the base's Serum, so that other channels keep their numbers.
        index = place if not numbers else len(parts.channels)
        if wanted["name"] in numbers:
            raise FLError(f"two channels are named {wanted['name']!r}")
        block = _serum_channel(template, index, wanted)
        parts.channels[index : index + 1] = [block]
        numbers[wanted["name"]] = index

    lengths: dict[str, tuple[int, float]] = {}
    count = 0
    for number, wanted in enumerate(patterns, 1):
        name, bars = str(wanted["name"]), float(wanted["bars"])
        if name in lengths or bars <= 0:
            raise FLError(f"pattern {name!r}: needs a name of its own and a length in bars")
        rows = []
        for channel, notes in wanted["notes"].items():
            if channel not in numbers:
                raise FLError(f"pattern {name!r}: no channel is named {channel!r}; there are {', '.join(numbers)}")
            rows += _rows(name, notes, numbers[channel], bars * BEATS, ppq)
        count += len(rows)
        rows.sort(key=lambda row: row[:2])
        lengths[name] = (number, bars)
        parts.patterns += [(PATTERN, _u16(number)), (NOTES, b"".join(row for *_, row in rows))]
        parts.pattern_names += [
            (PATTERN, _u16(number)), (PATTERN_NAME, _text(name)), (PATTERN_COLOR, _u32(_color(wanted.get("color")))),
            (157, _u32(-1)), (158, _u32(-1)), (PATTERN_LENGTH, _u32(round(bars * bar))),
        ]
    if count > MAX_NOTES:
        raise FLError(f"{count} notes are too many; repeat patterns with clips instead (at most {MAX_NOTES})")

    placed: list[tuple[int, int, int, int, int | None]] = []
    for clip in clips:
        name = str(clip["pattern"])
        if name not in lengths:
            raise FLError(f"a clip wants the pattern {name!r}; there are {', '.join(lengths)}")
        number, length = lengths[name]
        track, times = _place(f"clip of {name!r}", clip)
        start, offset = float(clip["bar"]), float(clip.get("offset_bars", 0))
        bars = float(clip.get("bars", length - offset))
        if start < 1 or bars <= 0 or offset < 0:
            raise FLError(f"clip of {name!r}: bars count from 1, and a clip needs a length")
        for turn in range(times):
            at = round((start - 1 + turn * bars) * bar)
            placed.append((at, PATTERN_CLIP + number, round(bars * bar), track, round(offset * bar)))

    for wanted in automation or []:
        name, points = str(wanted["name"]), wanted["points"]
        track, times = _place(f"automation {name!r}", wanted)
        try:
            points = [(float(at), float(value)) for at, value in points]
        except (TypeError, ValueError) as exc:
            raise FLError(f"automation {name!r}: points are [bar, value 0..1]") from exc
        bars = [at for at, _ in points]
        if len(points) < 2 or bars != sorted(bars) or bars[0] < 1 or not all(0 <= v <= 1 for _, v in points):
            raise FLError(f"automation {name!r}: give two or more points in order, bars from 1 on, values 0..1")
        if bars[-1] <= bars[0]:
            raise FLError(f"automation {name!r}: the points need to span some time")
        in_beats = [((at - bars[0]) * BEATS, value) for at, value in points]
        if wanted.get("channel") is None:
            index = next(
                (i for i, b in enumerate(parts.channels) if _get(b, CURVE) and _words(_get(b, NAME) or b"") == name), None
            )
            if index is None:
                raise FLError(f"automation {name!r}: give a channel and macro, or the name of a clip of the base project")
            _with_points(parts.channels[index], in_beats)
        else:
            macro = int(wanted.get("macro", 0))
            if wanted["channel"] not in numbers or not 1 <= macro <= 8:
                raise FLError(f"automation {name!r}: give one of the channels and a macro from 1 to 8")
            index, block = len(parts.channels), deepcopy(curve_block)
            _put(block, CHANNEL, _u16(index))
            _put(block, NAME, _text(name))
            _put(block, COLOR, _u32(_color(wanted.get("color"))))
            _with_points(block, in_beats)
            parts.channels.append(block)
            target = _u16(0x8000 | MACRO_1 + macro - 1, numbers[wanted["channel"]])
            parts.links.append((LINK, _u16(0, index) + _u32(0) + target + link[12:]))
        length = round((bars[-1] - bars[0]) * bar)
        for turn in range(times):
            placed.append((round((bars[0] - 1) * bar) + turn * length, index, length, track, None))

    rest = _without_clipper(parts.rest)[0] if base is None else parts.rest
    if master:
        rest = _with_clipper(rest, float(master.get("threshold", 1)), float(master.get("output_db", 0)))
    body = b"".join(_clip(number, *clip) for number, clip in enumerate(sorted(placed, key=lambda c: c[:2]), 1))
    rest = [(kind, body if kind == PLAYLIST else value) for kind, value in rest]
    parts.rest = _named_tracks(rest, {int(number): str(name) for number, name in (tracks or {}).items()})
    parts.join(file).save(output)
    return summary(output)


def summary(path: Path) -> dict[str, Any]:
    """What a project file holds, read back from the disk."""
    file = File.load(path)
    parts = Parts.of(file)
    (ppq,) = struct.unpack_from("<H", file.header, 4)
    playlist = _get(parts.rest, PLAYLIST) or b""
    ends = [sum(struct.unpack_from("<I4xI", playlist, at)) for at in range(0, len(playlist), 88)]
    notes = sum(len(value) // 24 for kind, value in file.events if kind == NOTES)
    return {
        "project": str(path),
        "channels": [
            {"number": i, "name": _words(_get(block, NAME) or b""), "fader_db": round(fader_db(_level(block)), 1)}
            for i, block in enumerate(parts.channels, 1)
            if not _get(block, CURVE) and _get(block, PLUGIN)
        ],
        "patterns": len({value for kind, value in file.events if kind == PATTERN}),
        "notes": notes,
        "clips": len(ends),
        "bars": round(max(ends, default=0) / ppq / BEATS, 2),
    }


def _level(block: list[Event]) -> int:
    return struct.unpack_from("<I", _get(block, LEVELS) or bytes(8), 4)[0]


def instruments(path: Path) -> dict[int, str]:
    """Channels that make sound themselves, by their index in the file; automation clips are channels too."""
    parts = Parts.of(File.load(path))
    return {i: _words(_get(b, NAME) or b"") for i, b in enumerate(parts.channels) if not _get(b, CURVE) and _get(b, PLUGIN)}


def solo(path: Path, output: Path, index: int, quieter: float) -> None:
    """A copy in which one instrument plays, `quieter` dB down and past the master's effects."""
    file = File.load(path)
    events = file.events
    starts = [i for i, (kind, _) in enumerate(events) if kind == CHANNEL]
    end = next(i for i, (kind, _) in enumerate(events) if kind == ARRANGEMENT)
    for number, (begin, stop) in enumerate(zip(starts, [*starts[1:], end])):
        block = events[begin:stop]
        if number == index:
            levels = _get(block, LEVELS) or b""
            lower = _fader(fader_db(_level(block)) - quieter)
            _put(block, LEVELS, levels[:4] + _u32(lower) + levels[8:])
        elif not _get(block, CURVE):
            _put(block, CHANNEL_ON, b"\0")
        events[begin:stop] = block
    events[end:] = _without_master_effects(events[end:])
    file.save(output)
