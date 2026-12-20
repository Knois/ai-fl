"""Reads FL Studio project files and writes new ones.

FL's API cannot load a preset into Serum, place a clip or save, but a project file holds all of
it. The format is undocumented: docs/fl-studio.md tells what was found. So channels, automation
clips and the master clipper are not made from scratch: base.flp, saved by FL, holds one of each,
and the new ones are copies of those with other contents. The mixer comes from there too, or from a
project of the user.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import mix
from ..serum import build, catalog
from ..serum.container import Preset, PresetError, pack, unpack
from ..serum.render import processor_tree
from . import effects
from .bridge import FLError
from .notes import pitch

BASE = Path(__file__).with_name("base.flp")

Event = tuple[int, bytes]

# Values of events below 64 have one byte, below 128 two, below 192 four, the rest a length in front.
CHANNEL_ON, CHANNEL_TYPE, TRACK_FLAG = 0, 21, 43
CHANNEL, PATTERN, SLOT_END, ARRANGEMENT, INSERT = 64, 65, 98, 99, 104
COLOR, CUT_GROUP, GROUP, SHOWN_GROUP, PATTERN_COLOR, PATTERN_LENGTH = 128, 132, 145, 146, 150, 164
PATTERN_NAME, SAMPLE, KIND, NAME, PLACE, PLUGIN, START, LEVELS, NOTES = 193, 196, 201, 203, 212, 213, 216, 219, 224
MIXER, LINK_TARGET, LINK, GROUP_NAME, PLAYLIST, CURVE, HEAD_END, TRACK, TRACK_NAME = (
    225, 226, 227, 231, 233, 234, 237, 238, 239
)
# What a mixer track has beside its slots. The routes are one byte for every mixer track up to the last that is reached.
INSERT_NAME, ROUTES, INSERT_FLAGS = 204, 235, 236
# Two numbers for every pattern, which FL does without.
PATTERN_REST = {252, 253}

CLIP_SIZE, NOTE_SIZE, TRACK_ON = 88, 24, 12
LINE = 0x02000000

# The mixer (225), the values at the start of the song (216) and links name a control by parameter and
# place: a channel's number, 0x4000 for the project, or 0x7000 + 64 per insert + slot.
CONTROL = struct.Struct("<IHHi")
PROJECT, MASTER = 0x4000, 0x7000
MUTE, MAIN_VOLUME, TEMPO = 7, (0, PROJECT), (5, PROJECT)
SLOT_ON, SLOT_MIX, VOLUME = 0x1F00, 0x1F01, 0x1FC0
PAN, PAN_FULL = 0x1FC1, 6400
# Pan, stereo separation and the three bands of the equalizer.
TONE = (PAN, 0x1FC2, 0x1FD0, 0x1FD1, 0x1FD2)
# The level of a route to mixer track n; there is no record of one that is unchanged.
SEND = 0x2000

CLIPPER = "Fruity Soft Clipper"
# Chunks of the wrapper: the VST3 class id, which no renaming in FL changes, and the state.
SERUM_ID, SERUM_STATE = b"XESVsfsPerum 2\0\0", 53
PLUGIN_ID = 52
# Where the state of a VST3's audio half starts in that chunk, as a length and the data.
PROCESSOR = 84

BEATS = 4
MAX_TRACK = 500
MAX_NOTES = 20_000
PATTERN_CLIP = 20480
MACRO_1 = 440
DEFAULT_COLOR = 0x565148

# A channel's volume is such a knob too; unchanged, it still adds 3 dB to its plugin's output.
FADER_FULL, FADER_GAIN = 12800, 3.01
# Beyond this the rest is done inside Serum, so that the faders stay where they can be moved both ways.
FADER_RANGE = (-20.0, 2.0)

OLD_BASE = "save it once with FL Studio 26 and try again"
# Tempo, the pattern that is selected, and whether the song plays or that pattern.
HEAD_TEMPO = re.compile(rb"\x9c(....)\x43..\x09[\x00\x01]", re.DOTALL)


def _u16(*values: int) -> bytes:
    return struct.pack(f"<{len(values)}H", *values)


def _u32(value: int) -> bytes:
    return struct.pack("<I", value & 0xFFFFFFFF)


def _text(value: str) -> bytes:
    return (value + "\0").encode("utf-16le")


def _words(value: bytes) -> str:
    return value.decode("utf-16le", "replace").rstrip("\0")


@contextmanager
def _explained(what: str) -> Iterator[None]:
    """Turns what Python says about a wrong value into an error that names the place."""
    try:
        yield
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError, struct.error) as exc:
        raise FLError(f"{what} has a value that does not fit: {exc}") from exc


def _fields(what: str, given: Any, needed: set[str], optional: set[str]) -> None:
    if not isinstance(given, dict):
        raise FLError(f"{what} must be an object with {', '.join(sorted(needed | optional))}, not {given!r}")
    if unknown := set(given) - needed - optional:
        raise FLError(f"{what} takes {', '.join(sorted(needed | optional))}, not {', '.join(map(str, unknown))}")
    if missing := needed - set(given):
        raise FLError(f"{what} lacks {', '.join(sorted(missing))}")


def _whole(what: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or not low <= value <= high:
        raise FLError(f"{what} must be a whole number from {low} to {high}, not {value!r}")
    return int(value)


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
        if not version or int(version[1]) < 26:
            raise FLError(f"{path.name} was saved by an older FL Studio; {OLD_BASE}")
        # The tempo may happen to hold the bytes that end this part.
        tempo = HEAD_TEMPO.search(data, start)
        place = data.find(bytes([HEAD_END, 16]), tempo.end() if tempo else start)
        if place < 0:
            raise FLError(f"{path.name} is damaged or of a format this tool does not know")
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
        data = self.dump()
        try:
            with path.open("xb") as file:
                try:
                    file.write(data)
                    file.flush()
                except OSError:
                    path.unlink()
                    raise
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
    rest: list[Event]
    # Those of the file itself are dropped.
    patterns: list[Event] = field(default_factory=list)
    pattern_names: list[Event] = field(default_factory=list)

    @classmethod
    def of(cls, file: File) -> Parts:
        events = file.events
        starts = [i for i, (kind, _) in enumerate(events) if kind == CHANNEL]
        end = next((i for i, (kind, _) in enumerate(events) if kind == ARRANGEMENT), None)
        if not starts or end is None or end < starts[-1]:
            raise FLError("the project has no channels or no Playlist")
        if sum(kind == ARRANGEMENT for kind, _ in events) > 1:
            raise FLError("the project has several arrangements; save a copy that has one")
        before = events[: starts[0]]
        links = [event for event in before if event[0] in (LINK_TARGET, LINK)]
        first_pattern = next((i for i, (kind, _) in enumerate(before) if kind == PATTERN), len(before))
        lead = [event for event in before[:first_pattern] if event[0] not in (LINK_TARGET, LINK)]
        blocks = [events[a:b] for a, b in zip(starts, [*starts[1:], end])]
        # What patterns are named, colored and so on follows the first channel.
        own = next((i for i, (kind, _) in enumerate(blocks[0]) if kind in PATTERN_REST | {PATTERN}), len(blocks[0]))
        blocks[0] = blocks[0][:own]
        return cls(lead, links, blocks, events[end:])

    def join(self, file: File) -> File:
        events = [*self.lead, *self.patterns, *self.links]
        for number, block in enumerate(self.channels):
            events += block
            if number == 0:
                events += self.pattern_names
        header = file.header[:2] + _u16(len(self.channels)) + file.header[4:]
        return File(header, file.raw, [*events, *self.rest])


def _in_song_mode(raw: bytes, tempo: float | None = None) -> bytes:
    """In pattern mode a render holds one pattern. Also sets another tempo."""
    found = list(HEAD_TEMPO.finditer(raw))
    if len(found) != 1:
        raise FLError("the project does not show its tempo where others have it")
    bpm = found[0][1] if tempo is None else _u32(round(tempo * 1000))
    return raw[: found[0].start()] + b"\x9c" + bpm + b"\x43\x01\x00\x09\x01" + raw[found[0].end() :]


def _with_tempo(raw: bytes, tempo: float) -> bytes:
    if not 10 <= tempo <= 522:
        raise FLError("the tempo must be between 10 and 522 BPM")
    meter = re.search(rb"\x50..\x11(.)\x12(.)", raw, re.DOTALL)
    if meter and meter.groups() != (b"\x04", b"\x04"):
        raise FLError("the base project is not in 4/4")
    return _in_song_mode(raw, tempo)


def _controls(records: bytes) -> dict[tuple[int, int], int]:
    if len(records) % CONTROL.size:
        raise FLError("the project's mixer has a form this tool does not know")
    return {(parameter, place): value for _, parameter, place, value in CONTROL.iter_unpack(records)}


def _with_controls(records: bytes, wanted: dict[tuple[int, int], int]) -> bytes:
    """Other values for those of these controls that the records hold."""
    return b"".join(
        CONTROL.pack(zero, parameter, place, wanted.get((parameter, place), value))
        for zero, parameter, place, value in CONTROL.iter_unpack(records)
    )


def _link_target(link: bytes) -> tuple[int, int]:
    return struct.unpack_from("<HH", link, 8)


def _cut(records: bytes, size: int) -> list[bytes]:
    if len(records) % size:
        raise FLError("the project has notes or Playlist clips of a form this tool does not know")
    return [records[at : at + size] for at in range(0, len(records), size)]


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


def _color(what: str, value: Any) -> int:
    if value is None:
        return DEFAULT_COLOR
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(value)):
        raise FLError(f"the color of {what} must look like #B33C4D, not {value!r}")
    red, green, blue = bytes.fromhex(value[1:])
    return red | green << 8 | blue << 16


def _fader(db: float) -> int:
    return round(FADER_FULL * mix.knob(db - FADER_GAIN))


def fader_db(place: int) -> float | None:
    """None where the fader is all the way down."""
    return round(mix.knob_db(place / FADER_FULL) + FADER_GAIN, 1) if place > 0 else None


def _serum_channel(template: list[Event], index: int, wanted: dict[str, Any], last_insert: int) -> list[Event]:
    insert = _whole(f"the insert of channel {wanted['name']!r}", wanted.get("insert", 0), 0, last_insert)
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
    _put(block, COLOR, _u32(_color(f"channel {wanted['name']!r}", wanted.get("color"))))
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
    body, last = b"", 0.0
    for number, (beat, value) in enumerate(points):
        body += struct.pack("<ddfI", beat - last, value, 0.0, LINE if number else 0)
        last = beat
    _put(block, CURVE, curve[:17] + _u32(len(points)) + body + curve[21 + 24 * count :])


def _rows(name: str, notes: list[Any], channel: int, beats: float, ppq: int) -> list[tuple[int, int, bytes]]:
    result = []
    for note in notes:
        try:
            if not isinstance(note, (list, tuple)):
                raise TypeError("it is no list")
            key, start, length, velocity = [*note, 0.8] if len(note) == 3 else note
            key, start, length, velocity = pitch(key), float(start), float(length), float(velocity)
        except (TypeError, ValueError) as exc:
            raise FLError(f"pattern {name!r}: a note is [pitch, start, length, velocity], not {note!r}") from exc
        except FLError as exc:
            raise FLError(f"pattern {name!r}: {exc}") from exc
        if not (0 <= start < beats and round(start * ppq) < round(beats * ppq) and length > 0):
            raise FLError(f"pattern {name!r}: the note {note!r} does not lie within its {beats:g} beats")
        if not 0 < velocity <= 1:
            raise FLError(f"pattern {name!r}: the velocity of {note!r} must be over 0 and at most 1")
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
        raise FLError("the project has no mixer")
    # Settings of the insert itself come before the effect in the first slot.
    first = next((i for i in range(marks[0]) if rest[i][0] == KIND), marks[0])
    return list(zip([first, *(mark + 1 for mark in marks)], marks))


def _master_effects(rest: list[Event]) -> list[str]:
    return [_words(rest[begin][1]) for begin, end in _slots(rest) if begin < end]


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
    """Put the clipper in place of the one the base has on its master, or else behind the effects there."""
    if not (0.05 <= threshold <= 1 and -26 <= output_db <= 5.6):
        raise FLError("the master clipper takes a threshold of 0.05 to 1 and an output_db of -26 to 5.6")
    slots = _slots(rest)
    effects = {slot: _words(rest[begin][1]) for slot, (begin, end) in enumerate(slots) if begin < end}
    slot = next((slot for slot, name in effects.items() if name == CLIPPER), max(effects, default=-1) + 1)
    if slot == len(slots):
        raise FLError(
            f"the last effect slot of the base project's master holds {effects[slot - 1]}, and the clipper has to come "
            "after it: move that up in FL and save, or leave master out"
        )
    contents = {PLUGIN: struct.pack("<II", *mix.clipper_settings(threshold, output_db))}
    clipper = []
    for kind, value in _without_clipper(Parts.of(File.load(BASE)).rest)[1]:
        clipper.append((kind, contents.get(kind, _u32(0) + _u32(slot) + value[8:] if kind == PLACE else value)))
    begin, end = slots[slot]
    working = {(SLOT_ON, MASTER + slot): 1, (SLOT_MIX, MASTER + slot): FADER_FULL}
    rest = rest[:begin] + clipper + rest[end:]
    return [(kind, _with_controls(value, working) if kind == MIXER else value) for kind, value in rest]


@dataclass
class Insert:
    """Where one mixer track lies among the events: its name if it has one, its slots and its routes."""

    name: int | None
    flags: int
    slots: list[tuple[int, int]]
    routes: int


def _inserts(rest: list[Event]) -> list[Insert]:
    """All mixer tracks by number, 0 being the master. The last one is "Current"."""
    result: list[Insert] = []
    name, flags, begin = None, 0, 0
    slots: list[tuple[int, int]] = []
    for i, (kind, _) in enumerate(rest):
        if kind == INSERT_NAME:
            name = i
        elif kind == INSERT_FLAGS:
            flags, begin, slots = i, i + 1, []
        elif kind == SLOT_END:
            slots.append((next((j for j in range(begin, i) if rest[j][0] == KIND), i), i))
            begin = i + 1
        elif kind == ROUTES:
            result.append(Insert(name, flags, slots, i))
            name = None
    if not result:
        raise FLError("the project has no mixer")
    return result


def _effect(name: str, state: bytes, insert: int, slot: int) -> list[Event]:
    place = struct.pack("<13I", insert, slot, 2, 0, 0x40, 0, 0, 0, 0, 0x10, 0x80, 0x9C, 0x41)
    return [(KIND, _text(name)), (PLACE, place), (155, _u32(0)), (COLOR, _u32(DEFAULT_COLOR)), (41, b"\0"), (PLUGIN, state)]


def _set_controls(parts: Parts, wanted: dict[tuple[int, int], int]) -> None:
    """Set controls of the mixer, also where automation made FL keep their value at the start of the song."""
    if sum(kind == MIXER for kind, _ in parts.rest) != 1:
        raise FLError("the project's mixer has a form this tool does not know")
    known = _controls(_get(parts.rest, MIXER))
    new = b"".join(CONTROL.pack(0, *key, value) for key, value in wanted.items() if key not in known)
    parts.rest = [(kind, _with_controls(value, wanted) + new if kind == MIXER else value) for kind, value in parts.rest]
    parts.lead = [(kind, _with_controls(value, wanted) if kind == START else value) for kind, value in parts.lead]


def with_effects(parts: Parts, chains: dict[int, list[dict[str, Any]]]) -> None:
    """Put effects into the first free slots of mixer tracks. Each has a plugin and its state, and may have on and mix."""
    inserts, result = _inserts(parts.rest), list(parts.rest)
    wanted: dict[tuple[int, int], int] = {}
    for number in sorted(chains, reverse=True):
        free = [slot for slot, (begin, end) in enumerate(inserts[number].slots) if begin == end]
        if len(free) < len(chains[number]):
            raise FLError(f"insert {number} has only {len(free)} free effect slots, not {len(chains[number])}")
        for slot, effect in sorted(zip(free, chains[number]), key=lambda pair: -pair[0]):
            at = inserts[number].slots[slot][1]
            result[at:at] = _effect(effect["plugin"], effect["state"], number, slot)
            place = MASTER + (number << 6) + slot
            wanted[SLOT_ON, place] = int(effect.get("on", True))
            wanted[SLOT_MIX, place] = round(FADER_FULL * effect.get("mix", 1))
    parts.rest = result
    _set_controls(parts, wanted)


def _loops(routes: list[set[int]], start: int) -> bool:
    """Whether sound that leaves this mixer track comes back to it."""
    seen, ahead = set(), [start]
    while ahead:
        for target in routes[ahead.pop()]:
            if target == start:
                return True
            if target not in seen:
                seen.add(target)
                ahead.append(target)
    return False


def _set_up_inserts(parts: Parts, wanted: list[dict[str, Any]]) -> list[int]:
    """Name, level, routes and effects of mixer tracks, beside what they have already. Returns their numbers."""
    places = _inserts(parts.rest)
    last = len(places) - 2
    before = [{to for to, on in enumerate(parts.rest[place.routes][1]) if on} for place in places]
    routes = [set(targets) for targets in before]
    levels: dict[tuple[int, int], int] = {}
    chains: dict[int, list[dict[str, Any]]] = {}
    names: dict[int, str] = {}
    for item in wanted:
        optional = {"name", "volume_db", "pan", "effects", "sends", "to_master"}
        _fields("an insert", item, {"insert"}, optional)
        number = _whole("the insert", item["insert"], 0, last)
        if number in chains:
            raise FLError(f"insert {number} is given twice")
        own, place = f"insert {number}", MASTER + (number << 6)
        given = {key: value for key, value in item.items() if value is not None}
        if number == 0 and {"sends", "to_master"} & set(given):
            raise FLError("insert 0 is the master, which sends nowhere")
        if "name" in given:
            names[number] = str(given["name"])
        if "volume_db" in given:
            levels[VOLUME, place] = _fader_at(f"volume_db of {own}", given["volume_db"])
        if "pan" in given:
            levels[PAN, place] = round(PAN_FULL * _between(f"pan of {own}", given["pan"], -1, 1))
        if "to_master" in given:
            (routes[number].add if _flag(f"to_master of {own}", given["to_master"]) else routes[number].discard)(0)
        sends = given.get("sends", {})
        if not isinstance(sends, dict):
            raise FLError(f'the sends of {own} look like {{"20": -12}}, the insert to send to and dB, not {sends!r}')
        for target, db in sends.items():
            to = _whole(f"the target of a send of {own}", int(target) if str(target).isdigit() else target, 1, last)
            routes[number].add(to)
            levels[SEND + to, place] = _fader_at(f"the send from {number} to {to}", db)
        with _explained(f"effects of {own}"):
            chains[number] = [_wanted_effect(own, effect, last) for effect in given.get("effects", [])]

    listening = [(number, effect) for number, chain in chains.items() for effect in chain if effect["sidechain"]]
    for number, effect in listening:
        source = effect["sidechain"]
        if number not in routes[source]:
            # A send turned down all the way is heard by the effects only.
            routes[source].add(number)
            levels[SEND + number, MASTER + (source << 6)] = 0
    for number in range(len(routes)):
        if _loops(routes, number):
            raise FLError(f"the sound of insert {number} would come back to it; change its sends")
    _renumber_sidechains(parts, places, before, routes)
    for number, effect in listening:
        place = _senders(routes, number).index(effect["sidechain"]) + 1
        effect["state"] = effects.with_sidechain(effect["plugin"], effect["state"], place)

    for place, targets in zip(places, routes):
        parts.rest[place.routes] = (ROUTES, bytes(int(to in targets) for to in range(max(targets, default=0) + 1)))
    _set_controls(parts, levels)
    with_effects(parts, chains)
    for number, name in sorted(names.items(), reverse=True):
        place = _inserts(parts.rest)[number]
        if place.name is None:
            parts.rest.insert(place.flags, (INSERT_NAME, _text(name)))
        else:
            parts.rest[place.name] = (INSERT_NAME, _text(name))
    return list(chains)


def _wanted_effect(own: str, effect: Any, last: int) -> dict[str, Any]:
    _fields(f"an effect on {own}", effect, {"plugin"}, {"preset", "settings", "mix", "on", "sidechain"})
    given = {key: value for key, value in effect.items() if value is not None}
    name = effects.plugin(given.get("plugin"))
    source = given.get("sidechain")
    return {
        "plugin": name,
        "state": effects.state(name, given.get("settings"), given.get("preset")),
        "mix": _between(f"the mix of {name}", given.get("mix", 1), 0, 1),
        "on": _flag(f"on of {name}", given.get("on", True)),
        "sidechain": None if source is None else _whole(f"the sidechain of {name}", source, 1, last),
    }


def _senders(routes: list[set[int]], number: int) -> list[int]:
    return [i for i, targets in enumerate(routes) if number in targets]


def _renumber_sidechains(
    parts: Parts, places: list[Insert], before: list[set[int]], routes: list[set[int]]
) -> None:
    """Effects of the base go by the place of their sidechain among the senders, which new and lost ones shift."""
    for number, place in enumerate(places):
        old, new = _senders(before, number), _senders(routes, number)
        for begin, end in place.slots if old != new else []:
            if begin == end:
                continue
            at = next((i for i in range(begin, end) if parts.rest[i][0] == PLUGIN), None)
            name, state = _words(parts.rest[begin][1]), parts.rest[at][1] if at else b""
            heard = effects.sidechain(name, state)
            if not heard or heard > len(old):
                continue
            if old[heard - 1] not in new:
                raise FLError(f"{name} on insert {number} of the base listens to insert {old[heard - 1]}; let that send there")
            parts.rest[at] = (PLUGIN, effects.with_sidechain(name, state, new.index(old[heard - 1]) + 1))


def _fader_at(what: str, db: Any) -> int:
    """Where a fader of the mixer stands; -inf and everything below -80 is all the way down."""
    if isinstance(db, bool) or not isinstance(db, (int, float)) or not db <= 5.6:
        raise FLError(f"{what} is a number of dB up to 5.6, not {db!r}")
    return round(FADER_FULL * mix.knob(float(db))) if db > -80 else 0


def _between(what: str, value: Any, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise FLError(f"{what} goes from {low} to {high}, not {value!r}")
    return float(value)


def _flag(what: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise FLError(f"{what} is true or false, not {value!r}")
    return value


def _set_tracks(rest: list[Event], names: dict[int, str], used: set[int]) -> list[Event]:
    """Name Playlist tracks, and switch those on that get clips: the base may have muted them."""
    result, number = [], 0
    for kind, value in rest:
        if kind == TRACK:
            (number,) = struct.unpack_from("<I", value)
            if number in used:
                value = value[:TRACK_ON] + b"\1" + value[TRACK_ON + 1 :]
        elif kind == TRACK_NAME and number in names:
            continue
        if kind == TRACK_FLAG and number in names:
            # FL sets this on every track that has a name.
            result += [(kind, b"\1"), (TRACK_NAME, _text(names[number]))]
            continue
        result.append((kind, value))
    return result


def _place(what: str, clip: dict[str, Any]) -> tuple[int, int]:
    """Track and number of repeats."""
    track = _whole(f"the Playlist track of {what}", clip["track"], 1, MAX_TRACK)
    return track, _whole(f"times of {what}", clip.get("times", 1), 1, 1000)


def _name(block: list[Event]) -> str:
    return _words(_get(block, NAME) or b"")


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
    inserts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Make a project of Serum channels. Each channel brings its sound as a Preset; bars count from 1.

    A base gives all it has but its patterns and clips.
    """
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

    models, groups = Parts.of(File.load(BASE)), _rack_groups(parts)
    for block in models.channels:
        _put(block, GROUP, groups[bool(_get(block, CURVE))])
    if base is None:
        parts.channels = [block for block in parts.channels if not _is_serum(block)]
        parts.rest = _without_clipper(parts.rest)[0]
    numbers = _add_channels(parts, models, channels)
    lengths = _add_patterns(parts, patterns, numbers, ppq)

    placed: list[Placed] = []
    for number, clip in enumerate(clips, 1):
        with _explained(f"clip {number}"):
            placed += _pattern_clips(number, clip, lengths, bar)
    used: set[int] = set()
    for number, wanted in enumerate(automation or [], 1):
        with _explained(f"automation {number}"):
            placed += _add_automation(number, parts, models, wanted, numbers, used, bar)

    clippers = _master_effects(parts.rest).count(CLIPPER)
    with _explained("inserts"):
        touched = _set_up_inserts(parts, inserts) if inserts else []
    rest = parts.rest
    if master:
        if _master_effects(rest).count(CLIPPER) > clippers:
            raise FLError(f"the master gets a {CLIPPER} from inserts and from master; leave one of them out")
        _fields("master", master, set(), {"threshold", "output_db"})
        with _explained("master"):
            rest = _with_clipper(rest, float(master.get("threshold", 1)), float(master.get("output_db", 0)))
    with _explained("a clip"):
        body = b"".join(_clip(number, *clip) for number, clip in enumerate(sorted(placed, key=lambda c: c[:2]), 1))
    rest = [(kind, body if kind == PLAYLIST else value) for kind, value in rest]
    names = {_whole("the number of a Playlist track", n, 1, MAX_TRACK): str(name) for n, name in (tracks or {}).items()}
    parts.rest = _set_tracks(rest, names, {track for _, _, _, track, _ in placed})
    # Where the tempo of the base is automated, its value at the start counts. The rack shows all groups.
    changed = {START: lambda value: _with_controls(value, {TEMPO: round(tempo * 1000)}), SHOWN_GROUP: lambda _: _u32(-1)}
    parts.lead = [(kind, changed[kind](value) if kind in changed else value) for kind, value in parts.lead]
    parts.join(file).save(output)
    return summary(output, touched)


def _rack_groups(parts: Parts) -> dict[bool, bytes]:
    """The Channel Rack group that new automation clips (True) and new instruments go to."""
    names = [_words(value) for kind, value in parts.lead if kind == GROUP_NAME]
    other = _u32(names.index("Unsorted") if "Unsorted" in names else 0)
    result = {True: other, False: other}
    for block in reversed(parts.channels):
        if _get(block, CURVE) or _get(block, PLUGIN):
            result[bool(_get(block, CURVE))] = _get(block, GROUP) or other
    return result


def _last_insert(rest: list[Event]) -> int:
    inserts = [place - MASTER >> 6 for parameter, place in _controls(_get(rest, MIXER) or b"") if parameter == VOLUME]
    # The highest number, 501, belongs to the track FL calls Current.
    return sorted([0, 0, *inserts])[-2]


# Start, item, length, track and offset of a Playlist clip, in ticks; automation has no offset.
Placed = tuple[int, int, int, int, int | None]


def _add_channels(parts: Parts, models: Parts, channels: list[dict[str, Any]]) -> dict[str, int]:
    """Append the new channels; their numbers by name."""
    if not channels:
        raise FLError("a project needs at least one channel")
    template = next(block for block in models.channels if _is_serum(block))
    last_insert = _last_insert(parts.rest)
    taken, numbers = {_name(block) for block in parts.channels}, {}
    for wanted in channels:
        name = wanted["name"]
        if not name or name in taken:
            raise FLError(f"channel {name!r}: the name is empty, used twice, or that of a channel of the base project")
        taken.add(name)
        numbers[name] = len(parts.channels)
        with _explained(f"channel {name!r}"):
            parts.channels.append(_serum_channel(template, numbers[name], wanted, last_insert))
    return numbers


def _add_patterns(
    parts: Parts, patterns: list[dict[str, Any]], numbers: dict[str, int], ppq: int
) -> dict[str, tuple[int, float]]:
    """Number and length in bars of every pattern by name."""
    lengths: dict[str, tuple[int, float]] = {}
    count = 0
    for number, wanted in enumerate(patterns, 1):
        _fields(f"pattern {number}", wanted, {"name", "bars", "notes"}, {"color"})
        name = str(wanted["name"])
        with _explained(f"pattern {name!r}"):
            bars, rows = float(wanted["bars"]), []
            if name in lengths or not 0 < bars <= 10_000:
                raise FLError(f"pattern {name!r}: needs a name of its own and a length in bars")
            for channel, notes in wanted["notes"].items():
                if channel not in numbers:
                    raise FLError(f"pattern {name!r}: no channel is named {channel!r}; there are {', '.join(numbers)}")
                rows += _rows(name, notes, numbers[channel], bars * BEATS, ppq)
            color = _u32(_color(f"pattern {name!r}", wanted.get("color")))
        count += len(rows)
        rows.sort(key=lambda row: row[:2])
        lengths[name] = (number, bars)
        if rows:
            parts.patterns += [(PATTERN, _u16(number)), (NOTES, b"".join(row for *_, row in rows))]
        parts.pattern_names += [
            (PATTERN, _u16(number)), (PATTERN_NAME, _text(name)), (PATTERN_COLOR, color),
            (157, _u32(-1)), (158, _u32(-1)), (PATTERN_LENGTH, _u32(round(bars * BEATS * ppq))),
        ]
    if count > MAX_NOTES:
        raise FLError(f"{count} notes are too many; repeat patterns with clips instead (at most {MAX_NOTES})")
    return lengths


def _pattern_clips(
    number: int, clip: dict[str, Any], lengths: dict[str, tuple[int, float]], bar: int
) -> list[Placed]:
    _fields(f"clip {number}", clip, {"pattern", "track", "bar"}, {"bars", "times", "offset_bars"})
    name = str(clip["pattern"])
    if name not in lengths:
        raise FLError(f"clip {number} wants the pattern {name!r}; there are {', '.join(lengths)}")
    item, length = lengths[name]
    what = f"clip {number} of {name!r} at bar {clip['bar']}"
    track, times = _place(what, clip)
    with _explained(what):
        start, offset = float(clip["bar"]), float(clip.get("offset_bars", 0))
        bars = float(clip.get("bars", length - offset))
        if start < 1:
            raise FLError(f"{what}: bars count from 1")
        if offset < 0 or offset + bars > length + 1e-6 or round(bars * bar) < 1:
            raise FLError(f"{what}: it must lie within the {length:g} bars of its pattern; use times to repeat it")
        return [
            (round((start - 1 + turn * bars) * bar), PATTERN_CLIP + item, round(bars * bar), track, round(offset * bar))
            for turn in range(times)
        ]


def _add_automation(
    number: int, parts: Parts, models: Parts, wanted: dict[str, Any], numbers: dict[str, int], used: set[int], bar: int
) -> list[Placed]:
    """A clip that turns a macro, or other points for a clip the base has."""
    _fields(f"automation {number}", wanted, {"name", "track", "points"}, {"channel", "macro", "times", "color"})
    name = str(wanted["name"])
    what = f"automation {name!r}"
    track, times = _place(what, wanted)
    try:
        points = [(float(at), float(value)) for at, value in wanted["points"]]
    except (TypeError, ValueError) as exc:
        raise FLError(f"{what}: points are [bar, value 0..1]") from exc
    bars = [at for at, _ in points]
    if len(points) < 2 or bars != sorted(bars) or bars[0] < 1 or not all(0 <= v <= 1 for _, v in points):
        raise FLError(f"{what}: give two or more points in order, bars from 1 on, values 0..1")
    if bars[-1] <= bars[0]:
        raise FLError(f"{what}: the points need to span some time")
    in_beats = [((at - bars[0]) * BEATS, value) for at, value in points]
    if wanted.get("channel") is None:
        known = {_name(block): i for i, block in reversed(list(enumerate(parts.channels))) if _get(block, CURVE)}
        if name not in known:
            raise FLError(
                f"{what}: give a channel and a macro, or the name of an automation clip of the base project: "
                f"{', '.join(known) or 'it has none'}"
            )
        index = known[name]
        if index in used:
            raise FLError(f"{what} appears twice, but has one curve: put all of it into one entry")
        _with_points(parts.channels[index], in_beats)
    else:
        macro = _whole(f"the macro of {what}", wanted.get("macro"), 1, 8)
        if wanted["channel"] not in numbers:
            raise FLError(f"{what}: no new channel is named {wanted['channel']!r}; there are {', '.join(numbers)}")
        index = len(parts.channels)
        block = deepcopy(next(block for block in models.channels if _get(block, CURVE)))
        _put(block, CHANNEL, _u16(index))
        _put(block, NAME, _text(name))
        _put(block, COLOR, _u32(_color(what, wanted.get("color"))))
        _with_points(block, in_beats)
        parts.channels.append(block)
        link = next(value for kind, value in models.links if kind == LINK)
        target = _u16(0x8000 | MACRO_1 + macro - 1, numbers[wanted["channel"]])
        parts.links.append((LINK, _u16(0, index) + _u32(0) + target + link[12:]))
    used.add(index)
    length = round((bars[-1] - bars[0]) * bar)
    return [(round((bars[0] - 1) * bar) + turn * length, index, length, track, None) for turn in range(times)]


def _insert_summary(rest: list[Event], number: int) -> dict[str, Any]:
    place = _inserts(rest)[number]
    return {
        "insert": number,
        "name": _words(rest[place.name][1]) if place.name is not None else None,
        "slots": {slot: _words(rest[begin][1]) for slot, (begin, end) in enumerate(place.slots, 1) if begin < end},
        "sends_to": [to for to, on in enumerate(rest[place.routes][1]) if on],
    }


def summary(path: Path, inserts: list[int] | None = None) -> dict[str, Any]:
    """What a project file holds, read back from the disk, and some of its mixer tracks if asked for."""
    file = File.load(path)
    parts = Parts.of(file)
    (ppq,) = struct.unpack_from("<H", file.header, 4)
    playlist = _get(parts.rest, PLAYLIST) or b""
    ends = [sum(struct.unpack_from("<I4xI", playlist, at)) for at in range(0, len(playlist), CLIP_SIZE)]
    notes = sum(len(value) // NOTE_SIZE for kind, value in file.events if kind == NOTES)
    return {
        "project": str(path),
        "channels": [
            {"number": i, "name": _name(block), "fader_db": fader_db(_level(block))}
            for i, block in enumerate(parts.channels, 1)
            if not _get(block, CURVE) and _get(block, PLUGIN)
        ],
        "patterns": len({value for kind, value in file.events if kind == PATTERN}),
        "notes": notes,
        "clips": len(ends),
        "bars": round(max(ends, default=0) / ppq / BEATS, 2),
    } | ({"inserts": [_insert_summary(parts.rest, number) for number in inserts]} if inserts else {})


def _level(block: list[Event]) -> int:
    return struct.unpack_from("<I", _get(block, LEVELS) or bytes(8), 4)[0]


def _item(clip: bytes) -> int:
    """What a Playlist clip plays: 20480 + a pattern, or the number of a channel."""
    return struct.unpack_from("<H", clip, 6)[0]


def _player(note: bytes) -> int:
    """The number of the channel that plays a note."""
    return struct.unpack_from("<H", note, 6)[0]


def instruments(path: Path) -> dict[int, str]:
    """Channels the Playlist lets play, whatever their kind, by index in the file and under a name each."""
    events = File.load(path).events
    parts = Parts.of(File(b"", b"", events))
    muted = {struct.unpack_from("<I", value)[0] for kind, value in parts.rest if kind == TRACK and not value[TRACK_ON]}
    clips = _cut(_get(parts.rest, PLAYLIST) or b"", CLIP_SIZE)
    items = {_item(clip) for clip in clips if MAX_TRACK - struct.unpack_from("<H", clip, 12)[0] not in muted}
    # Audio clips lie in the Playlist themselves, all others play the notes of a pattern there.
    playing, pattern = {item for item in items if item < PATTERN_CLIP}, 0
    for kind, value in events:
        if kind == PATTERN:
            (pattern,) = struct.unpack("<H", value)
        elif kind == NOTES and PATTERN_CLIP + pattern in items:
            playing |= {_player(note) for note in _cut(value, NOTE_SIZE)}
    switched = {place for parameter, place in map(_link_target, (v for k, v in parts.links if k == LINK)) if parameter == MUTE}
    result: dict[int, str] = {}
    for index, block in enumerate(parts.channels):
        off = _get(block, CHANNEL_ON) == b"\0" and index not in switched
        if index not in playing or _get(block, CURVE) or off:
            continue
        name = _name(block) or Path(_words(_get(block, SAMPLE) or b"").replace("\\", "/")).stem or f"Channel {index + 1}"
        result[index] = f"{name} ({index + 1})" if name in result.values() else name
    return result


def solo(path: Path, output: Path, index: int, quieter: float) -> None:
    """A copy in which only one channel has anything to play, past whatever the master does to it.

    The others are not switched off, as automation could switch them on again. The copy is `quieter` dB
    down at the master fader, as effects on other mixer tracks would answer to a quieter channel.
    """
    file = File.load(path)
    file.raw = _in_song_mode(file.raw)
    curves = {i for i, block in enumerate(Parts.of(file).channels) if _get(block, CURVE)}
    end = next(i for i, (kind, _) in enumerate(file.events) if kind == ARRANGEMENT)
    neutral = {(tone, MASTER): 0 for tone in TONE} | {MAIN_VOLUME: FADER_FULL}
    neutral[VOLUME, MASTER] = round(FADER_FULL * mix.knob(-quieter))
    result: list[Event] = []
    for kind, value in [*file.events[:end], *_without_master_effects(file.events[end:])]:
        if kind == NOTES:
            value = b"".join(note for note in _cut(value, NOTE_SIZE) if _player(note) == index)
            if not value:
                # FL writes a pattern's number here only if notes follow.
                if result[-1][0] == PATTERN:
                    result.pop()
                continue
        elif kind == PLAYLIST:
            clips = _cut(value, CLIP_SIZE)
            value = b"".join(clip for clip in clips if _item(clip) >= PATTERN_CLIP or _item(clip) in curves | {index})
        elif kind == MIXER and (VOLUME, MASTER) not in _controls(value):
            raise FLError("the project's mixer has no master fader where others have it")
        elif kind == LINK and _link_target(value) in neutral:
            continue
        if kind in (MIXER, START):
            value = _with_controls(value, neutral)
        result.append((kind, value))
    file.events = result
    file.save(output)
