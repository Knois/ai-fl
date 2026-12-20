"""Projects written by flp.py, taken apart again byte by byte. FL itself is not started."""

import math
import re
import struct
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from ai_fl import mix, server
from ai_fl.fl import effects, flp, render
from ai_fl.fl.bridge import FLError
from ai_fl.fl.flp import BASE, File, Parts
from ai_fl.serum import build, catalog
from ai_fl.serum.container import unpack
from ai_fl.serum.render import processor_tree

pytestmark = pytest.mark.skipif(not any(catalog.preset_files()), reason="Serum 2 presets are not installed")

BAR = 4 * 96


def sound(name, **more):
    preset = build.build(catalog.load(), {"osc_a": {"volume": 0.5}, "macro2": {"name": "OPEN", "value": 10}, **more})
    build.rename(preset, name, "", ["Wavetable"])
    return preset


def song(**changes):
    return {
        "tempo": 107.5,
        "channels": [
            {"name": "Bass", "preset": sound("NR Bass"), "insert": 2, "volume_db": -6.17, "color": "#4D3CB3"},
            {"name": "Lead", "preset": sound("NR Lead", sub={"volume": 0.3}), "insert": 8, "volume_db": 15},
        ],
        "patterns": [
            {"name": "Both", "bars": 2, "notes": {"Lead": [["C5", 4, 1.5]], "Bass": [[36, 0, 0.5, 0.9], [38, 7, 4, 0.5]]}},
            {"name": "Lead only", "bars": 1, "notes": {"Lead": [[64, 0.25, 0.25]]}},
        ],
        "clips": [
            {"pattern": "Both", "track": 3, "bar": 1, "times": 2},
            {"pattern": "Both", "track": 3, "bar": 9, "bars": 1, "offset_bars": 1},
            {"pattern": "Lead only", "track": 24, "bar": 5},
        ],
        "automation": [
            {"name": "Lead opens", "channel": "Lead", "macro": 2, "track": 25, "points": [[1, 0], [3, 0.5], [5, 1]]},
            {"name": "kick chain", "track": 12, "points": [[5, 0.8], [5.01, 0.5], [5.25, 0.8]], "times": 4},
        ],
        "tracks": {3: "Bass line", 24: "Бас"},
        "master": {"threshold": 0.6, "output_db": -5},
        **changes,
    }


@pytest.fixture
def written(tmp_path):
    def run(**changes):
        path = tmp_path / f"{len(list(tmp_path.iterdir()))}.flp"
        return path, flp.write(path, **song(**changes))

    return run


@pytest.fixture
def changed(tmp_path):
    """A copy of a project whose events went through a function."""

    def run(path, change, raw=lambda raw: raw):
        file = File.load(path)
        file.raw, file.events = raw(file.raw), change(file.events)
        output = tmp_path / f"{len(list(tmp_path.iterdir()))} changed.flp"
        file.save(output)
        return output

    return run


def with_channel(path, name, **events):
    """A change for `changed`: other events for one channel, None to take one away. Names are those in flp."""

    def change(all_events):
        result, inside = [], False
        wanted = {getattr(flp, kind): value for kind, value in events.items()}
        index = named(path)[name][0]
        for kind, value in all_events:
            if kind in (flp.CHANNEL, flp.ARRANGEMENT):
                inside = kind == flp.CHANNEL and value == struct.pack("<H", index)
            if inside and kind in wanted:
                value = wanted[kind]
            if value is not None:
                result.append((kind, value))
        return result

    return change


def named(path):
    return {flp._words(flp._get(b, flp.NAME) or b""): (i, b) for i, b in enumerate(Parts.of(File.load(path)).channels)}


def controls(path, kind=flp.MIXER):
    """Values by (parameter, place) of the mixer, or those at the start of the song."""
    return {record[1:3]: record[3] for record in struct.iter_unpack("<IHHi", flp._get(File.load(path).events, kind))}


def with_controls(wanted, kind=flp.MIXER):
    """A change for `changed`: puts records behind the others, or values into those there are."""

    def change(events):
        records = {r[1:3]: r for r in struct.iter_unpack("<IHHi", flp._get(events, kind))}
        records |= {key: (0, *key, value) for key, value in wanted.items()}
        return [(k, b"".join(struct.pack("<IHHi", *r) for r in records.values()) if k == kind else v) for k, v in events]

    return change


def links(path):
    """(channel of the clip, parameter, place) of every automated control."""
    return [struct.unpack_from("<2xH4xHH", v) for k, v in File.load(path).events if k == flp.LINK]


def with_link(clip, parameter, place):
    def change(events):
        at = next(i for i, (kind, _) in enumerate(events) if kind == flp.LINK)
        link = struct.pack("<HHIHH", 0, clip, 0, parameter, place) + events[at][1][12:]
        return [*events[:at], (flp.LINK, link), *events[at:]]

    return change


def song_mode(path):
    """Whether FL would render the Playlist, and not one pattern."""
    return re.search(rb"\x9c....\x43..\x09(.)", File.load(path).raw, re.DOTALL)[1] == b"\1"


def decibels(place):
    """What a knob at this place does to the level, 12800 being 0 dB."""
    return 20 * math.log10((math.exp(2.4 * place / 12800) - 1) / (math.exp(2.4) - 1))


def playlist(path):
    """(start bar, item, bars, track, offset in bars) of every clip."""
    data = flp._get(File.load(path).events, flp.PLAYLIST)
    assert len(data) % 88 == 0
    result = []
    for at in range(0, len(data), 88):
        start, _, item, length, track = struct.unpack_from("<IHHIH", data, at)
        offset = struct.unpack_from("<i", data, at + 24)[0] / BAR if item > flp.PATTERN_CLIP else None
        result.append((1 + start / BAR, item, length / BAR, 500 - track, offset))
    return result


def test_a_project_survives_reading_and_writing():
    assert File.load(BASE).dump() == BASE.read_bytes()


def test_the_base_holds_nothing_but_the_template():
    base = flp.summary(BASE)
    assert (base["patterns"], base["notes"], base["clips"]) == (0, 0, 0)
    assert list(named(BASE)) == ["", "kick chain", "snare chain", "Serum 2"]


def test_summary_is_what_was_asked_for(written):
    _, result = written()
    assert result["channels"] == [
        {"number": 4, "name": "Bass", "fader_db": -6.2}, {"number": 5, "name": "Lead", "fader_db": 2.0}
    ]
    assert {k: result[k] for k in ("patterns", "notes", "clips", "bars")} == {"patterns": 2, "notes": 4, "clips": 9, "bars": 9}


def test_notes_reach_their_channels(written):
    path, _ = written()
    channels = named(path)
    first, second = (value for kind, value in File.load(path).events if kind == flp.NOTES)
    rows = [struct.unpack("<IHHIHHBBBBBBBB", first[i : i + 24]) for i in range(0, len(first), 24)]
    # Start and length in ticks of 96 a beat; the last note is cut at the end of its pattern.
    assert [(r[0], r[2], r[3], r[4], r[11]) for r in rows] == [
        (0, channels["Bass"][0], 48, 36, 115), (384, channels["Lead"][0], 144, 60, 102), (672, channels["Bass"][0], 96, 38, 64),
    ]
    assert struct.unpack_from("<IHH", second) == (24, 0x4000, channels["Lead"][0])


def test_clips_lie_where_they_were_put(written):
    path, _ = written()
    channels = named(path)
    both, lead = flp.PATTERN_CLIP + 1, flp.PATTERN_CLIP + 2
    clips = playlist(path)
    assert [c for c in clips if c[1] > flp.PATTERN_CLIP] == [(1, both, 2, 3, 0), (3, both, 2, 3, 0), (5, lead, 1, 24, 0), (9, both, 1, 3, 1)]
    assert [c for c in clips if c[1] == channels["Lead opens"][0]] == [(1, channels["Lead opens"][0], 4, 25, None)]
    assert [c[0] for c in clips if c[1] == channels["kick chain"][0]] == [5, 5.25, 5.5, 5.75]
    assert clips == sorted(clips, key=lambda c: c[0])


def points(block):
    data, result, beat = flp._get(block, flp.CURVE), [], 0.0
    for i in range(struct.unpack_from("<I", data, 17)[0]):
        step, value = struct.unpack_from("<dd", data, 21 + 24 * i)
        beat += step
        result.append((round(beat, 4), round(value, 4)))
    return result


def test_automation_turns_the_right_macro(written):
    path, _ = written()
    channels = named(path)
    index, block = channels["Lead opens"]
    assert points(block) == [(0, 0), (8, 0.5), (16, 1)]
    assert points(channels["kick chain"][1]) == [(0, 0.8), (0.04, 0.5), (1, 0.8)]
    new = [v for k, v in File.load(path).events if k == flp.LINK if struct.unpack_from("<H", v, 2)[0] == index]
    assert [struct.unpack_from("<HH", v, 8) for v in new] == [(0x8000 | 441, channels["Lead"][0])]
    before = [v for k, v in File.load(BASE).events if k == flp.LINK]
    assert [v for k, v in File.load(path).events if k == flp.LINK][: len(before)] == before


def states(block):
    chunk = dict(flp._chunks(flp._get(block, flp.PLUGIN)))[flp.SERUM_STATE]
    (size,) = struct.unpack_from("<Q", chunk, flp.PROCESSOR)
    rest = chunk[flp.PROCESSOR + 8 + size :]
    (other,) = struct.unpack_from("<Q", rest, 4)
    return unpack(chunk[flp.PROCESSOR + 8 :][:size]), unpack(rest[12 : 12 + other]), rest[12 + other :]


def test_serum_gets_the_sound_and_its_names(written):
    path, _ = written()
    channels = named(path)
    (header, tree), (editor_header, editor), parameters = states(channels["Bass"][1])
    assert tree == processor_tree(sound("NR Bass")) and header["component"] == "processor"
    assert editor["presetName"] == editor_header["presetName"] == "NR Bass"
    assert editor["Macro1"]["name"] == "OPEN"
    assert parameters == states(named(BASE)["Serum 2"][1])[2]


def test_gain_the_fader_lacks_is_added_inside_serum(written):
    path, _ = written()
    channels = named(path)
    chains = [states(channels[name][1])[0][1]["FXRack0"]["FX"] for name in ("Bass", "Lead")]
    assert not chains[0]
    levels = [unit["FXUtils"]["plainParams"] for unit in chains[1]]
    added = sum(40 * np.log10(next(iter(p.values())) / 0.5) for p in levels)
    # The fader at rest adds 3 dB to what Serum puts out.
    assert added + decibels(flp._level(channels["Lead"][1])) + 3.01 == pytest.approx(15, abs=0.01)
    assert flp._get(channels["Lead"][1], flp.INSERT) == b"\x08\0"
    assert flp._get(channels["Bass"][1], flp.COLOR) == bytes.fromhex("4d3cb300")
    assert all(flp._get(channels[name][1], flp.CUT_GROUP) == bytes(4) for name in ("Bass", "Lead"))


def test_tempo_and_song_mode(written):
    raw = File.load(written()[0]).raw
    assert re.search(rb"\x9c(....)\x43\x01\x00\x09\x01", raw, re.DOTALL)[1] == struct.pack("<I", 107500)
    assert len(raw) == len(File.load(BASE).raw)


def master_effects(path):
    rest = Parts.of(File.load(path)).rest
    return [(flp._words(rest[a][1]), flp._get(rest[a:b], flp.PLUGIN)) for a, b in flp._slots(rest) if a < b]


def test_master_clipper_only_when_asked_for(written):
    assert master_effects(written(master=None)[0]) == []
    assert master_effects(written()[0]) == [(flp.CLIPPER, struct.pack("<II", 77, 101))]


def test_track_names_also_where_there_was_none(written):
    events, names, flagged, number = File.load(written()[0]).events, {}, set(), 0
    for kind, value in events:
        if kind == flp.TRACK:
            (number,) = struct.unpack_from("<I", value)
        elif kind == flp.TRACK_FLAG and value == b"\1":
            flagged.add(number)
        elif kind == flp.TRACK_NAME:
            assert number not in names
            names[number] = flp._words(value)
    assert (names[3], names[24]) == ("Bass line", "Бас") and names[11] == "KICK"
    assert flagged == set(names)


NEXT = {
    "channels": [{"name": "Pad", "preset": None, "insert": 6}],
    "patterns": [{"name": "Pad", "bars": 1, "notes": {"Pad": [[60, 0, 4]]}}],
    "clips": [{"pattern": "Pad", "track": 5, "bar": 2}],
    "automation": None,
    "tracks": None,
    "master": None,
}


def following(**changes):
    """A song for a base that has the channels of song() already."""
    wanted = {**NEXT, **changes}
    return song(**{**wanted, "channels": [channel | {"preset": sound("NR Pad")} for channel in wanted["channels"]]})


def test_a_written_project_can_be_the_next_base(written, tmp_path):
    first, _ = written()
    result = flp.write(tmp_path / "second.flp", **following(base=first))
    assert [c["name"] for c in result["channels"]] == ["Bass", "Lead", "Pad"]
    assert (result["patterns"], result["notes"], result["clips"]) == (1, 1, 1)
    before, after = named(first), named(tmp_path / "second.flp")
    assert all(after[name] == before[name] for name in before)
    assert states(after["Pad"][1])[0][1] == processor_tree(sound("NR Pad"))
    # Nobody asked for another clipper, so the base keeps its own.
    assert master_effects(tmp_path / "second.flp") == master_effects(first)


def test_the_first_channel_of_the_base_may_lack_what_fl_adds_there(written, changed, tmp_path):
    base = changed(written()[0], lambda events: [e for e in events if e[0] not in (252, 253)])
    result = flp.write(tmp_path / "second.flp", **following(base=base))
    assert (result["patterns"], result["notes"], result["clips"]) == (1, 1, 1)


def test_the_base_may_have_any_pattern_selected(changed, tmp_path):
    def select(raw):
        return re.sub(rb"(\x9c....\x43)\x01\x00", lambda found: found[1] + b"\x07\x00", raw, flags=re.DOTALL)

    base = changed(BASE, lambda events: events, select)
    flp.write(tmp_path / "song.flp", **song(base=base))
    assert re.search(rb"\x9c(....)\x43\x01\x00\x09\x01", File.load(tmp_path / "song.flp").raw, re.DOTALL)


def test_the_base_must_be_in_four_four(changed, tmp_path):
    base = changed(BASE, lambda events: events, lambda raw: raw.replace(b"\x11\x04\x12\x04", b"\x11\x03\x12\x04"))
    with pytest.raises(FLError, match="4/4"):
        flp.write(tmp_path / "song.flp", **song(base=base))


def test_new_channels_inherit_nothing_from_the_serum_of_the_base(written, changed, tmp_path):
    first, _ = written()
    off = with_channel(first, "Bass", CHANNEL_ON=b"\0", LEVELS=struct.pack("<6i", 0, 100, 0, 256, 0, 0))
    flp.write(tmp_path / "next.flp", **following(base=changed(first, off)))
    channels = named(tmp_path / "next.flp")
    assert flp._get(channels["Bass"][1], flp.CHANNEL_ON) == b"\0"
    assert flp._get(channels["Pad"][1], flp.CHANNEL_ON) == b"\1"
    assert flp._get(channels["Pad"][1], flp.LEVELS) == flp._get(named(written(
        channels=[{"name": "Pad", "preset": sound("NR Pad")}], patterns=[], clips=[], automation=None
    )[0])["Pad"][1], flp.LEVELS)


def test_the_base_needs_neither_serum_nor_automation(changed, tmp_path):
    def only_the_first(events):
        starts = [i for i, (kind, _) in enumerate(events) if kind == flp.CHANNEL]
        end = next(i for i, (kind, _) in enumerate(events) if kind == flp.ARRANGEMENT)
        return [e for e in events[: starts[1]] if e[0] != flp.LINK] + events[end:]

    base = changed(BASE, only_the_first)
    automation = [{"name": "Opens", "channel": "Lead", "macro": 1, "track": 9, "points": [[1, 0], [2, 1]]}]
    result = flp.write(tmp_path / "song.flp", **song(base=base, automation=automation))
    assert list(named(tmp_path / "song.flp")) == ["", "Bass", "Lead", "Opens"]
    assert result["clips"] == 5


def test_a_clipper_of_the_base_is_set_and_not_doubled(written, tmp_path):
    first, _ = written()
    flp.write(tmp_path / "next.flp", **following(base=first, master={"threshold": 1, "output_db": 0}))
    assert master_effects(tmp_path / "next.flp") == [(flp.CLIPPER, struct.pack("<II", 128, 128))]


def effect(slot, name="Emphasizer"):
    return [(flp.KIND, flp._text(name)), (flp.PLACE, struct.pack("<II", 0, slot) + bytes(44)), (flp.PLUGIN, b"state")]


def with_effect(slot, name="Emphasizer"):
    """A change for `changed`: something in a slot of the master."""

    def change(events):
        end = [i for i, (kind, _) in enumerate(events) if kind == flp.SLOT_END][slot]
        return [*events[:end], *effect(slot, name), *events[end:]]

    return change


def master_slots(path):
    """Name and stored place of the effect in every slot of the master."""
    rest, result = Parts.of(File.load(path)).rest, {}
    for slot, (begin, end) in enumerate(flp._slots(rest)):
        if begin < end:
            place = struct.unpack_from("<II", flp._get(rest[begin:end], flp.PLACE))
            result[slot] = (flp._words(rest[begin][1]), place)
    return result


def test_the_clipper_goes_behind_the_effects_of_the_base(written, changed, tmp_path):
    bare, _ = written(master=None)
    off = with_controls({(0x1F00, 0x7004): 0, (0x1F01, 0x7004): 0, (0x1F00, 0x7003): 0})
    base = changed(changed(bare, with_effect(3)), off)
    flp.write(tmp_path / "next.flp", **following(base=base, master={"threshold": 0.5}))
    assert master_slots(tmp_path / "next.flp") == {3: ("Emphasizer", (0, 3)), 4: (flp.CLIPPER, (0, 4))}
    mixer = controls(tmp_path / "next.flp")
    assert [mixer[0x1F00, 0x7004], mixer[0x1F01, 0x7004], mixer[0x1F00, 0x7003]] == [1, 12800, 0]


def test_the_clipper_keeps_the_place_it_has_in_the_base(written, changed, tmp_path):
    base = changed(written()[0], with_effect(6))
    flp.write(tmp_path / "next.flp", **following(base=base, master={"threshold": 0.5}))
    assert master_slots(tmp_path / "next.flp") == {0: (flp.CLIPPER, (0, 0)), 6: ("Emphasizer", (0, 6))}
    assert master_effects(tmp_path / "next.flp")[0] == (flp.CLIPPER, struct.pack("<II", 64, 128))


def test_a_base_without_room_for_the_clipper(written, changed, tmp_path):
    base = changed(written(master=None)[0], with_effect(9))
    with pytest.raises(FLError, match="holds Emphasizer.*move that up in FL and save, or leave master out"):
        flp.write(tmp_path / "next.flp", **following(base=base, master={"threshold": 0.5}))


def test_a_base_with_automated_tempo_and_muted_tracks(written, changed, tmp_path):
    first = changed(written()[0], with_controls({(5, 0x4000): 99000, (0x8001, 0x7087): 77}, flp.START))
    flp.write(tmp_path / "next.flp", **following(base=changed(first, with_muted_tracks(5, 6))))
    start = controls(tmp_path / "next.flp", flp.START)
    assert (start[5, 0x4000], start[0x8001, 0x7087]) == (107500, 77)
    tracks = [value for kind, value in File.load(tmp_path / "next.flp").events if kind == flp.TRACK]
    assert [tracks[number - 1][12] for number in (4, 5, 6)] == [1, 1, 0]


def test_a_smaller_mixer_has_fewer_inserts(written, changed, tmp_path):
    def small(events):
        mixer = [r for r in struct.iter_unpack("<IHHi", flp._get(events, flp.MIXER)) if r[2] < 0x7000 + 17 * 64 or r[2] > 0xE000]
        return [(k, b"".join(struct.pack("<IHHi", *r) for r in mixer) if k == flp.MIXER else v) for k, v in events]

    base = changed(written()[0], small)
    flp.write(tmp_path / "next.flp", **following(base=base, channels=[{"name": "Pad", "insert": 16}]))
    with pytest.raises(FLError, match="insert of channel 'Pad' must be a whole number from 0 to 16, not 17"):
        flp.write(tmp_path / "more.flp", **following(base=base, channels=[{"name": "Pad", "insert": 17}]))


def test_new_channels_go_to_the_rack_group_of_their_kind(written, changed, tmp_path):
    def groups(path):
        return {name: struct.unpack("<i", flp._get(block, 145))[0] for name, (_, block) in named(path).items()}

    assert groups(written()[0]) == {"": 1, "kick chain": 0, "snare chain": 0, "Bass": 1, "Lead": 1, "Lead opens": 0}

    def regrouped(events):
        names = [(flp.GROUP_NAME, flp._text(name)) for name in ("Audio", "Automation", "Unsorted")]
        head, rest = events[:1], [event for event in events[1:] if event[0] != flp.GROUP_NAME]
        shift = {flp.GROUP: lambda v: struct.pack("<i", struct.unpack("<i", v)[0] + 1), flp.SHOWN_GROUP: lambda v: b"\0" * 4}
        return head + names + [(k, shift[k](v) if k in shift else v) for k, v in rest]

    base = changed(written()[0], regrouped)
    automation = [{"name": "Opens", "channel": "Pad", "macro": 1, "track": 9, "points": [[1, 0], [2, 1]]}]
    flp.write(tmp_path / "next.flp", **following(base=base, automation=automation))
    assert (groups(tmp_path / "next.flp")["Pad"], groups(tmp_path / "next.flp")["Opens"]) == (2, 1)
    assert dict(Parts.of(File.load(tmp_path / "next.flp")).lead)[flp.SHOWN_GROUP] == b"\xff" * 4


def test_the_header_counts_the_channels(written):
    path, _ = written()
    assert struct.unpack("<HHH", File.load(path).header) == (0, 6, 96)


def test_the_base_may_count_finer(written, tmp_path):
    file = File.load(written()[0])
    file.header = struct.pack("<HHH", 0, 6, 192)
    file.save(tmp_path / "fine.flp")
    assert flp.write(tmp_path / "next.flp", **following(base=tmp_path / "fine.flp"))["bars"] == 2
    data = flp._get(File.load(tmp_path / "next.flp").events, flp.PLAYLIST)
    assert struct.unpack_from("<I4xI", data) == (2 * BAR, 2 * BAR)


def test_pattern_settings_of_the_base_are_all_gone(written):
    path, _ = written()
    block = [kind for kind, _ in File.load(path).events]
    assert {252, 253} & {kind for kind, _ in File.load(BASE).events} and not {252, 253} & set(block)


def test_patterns_have_their_lengths(written):
    lengths = [value for kind, value in File.load(written()[0]).events if kind == flp.PATTERN_LENGTH]
    assert lengths == [struct.pack("<I", 2 * BAR), struct.pack("<I", BAR)]


def test_several_arrangements_are_refused(written, changed, tmp_path):
    twice = changed(written()[0], lambda events: [*events, (flp.ARRANGEMENT, b"\1\0")])
    with pytest.raises(FLError, match="several arrangements"):
        flp.write(tmp_path / "next.flp", **following(base=twice))


def test_a_pattern_without_notes_is_only_named(written):
    path, result = written(patterns=[{"name": "Empty", "bars": 4, "notes": {}}], clips=[CLIP | {"pattern": "Empty"}])
    assert (result["patterns"], result["notes"]) == (1, 0)
    assert not [value for kind, value in File.load(path).events if kind == flp.NOTES]


def test_a_failed_write_leaves_nothing_behind(tmp_path):
    def full(data):
        raise OSError("no space left")

    class FullDisk(type(tmp_path)):
        @contextmanager
        def open(self, mode):
            with super().open(mode):
                yield SimpleNamespace(write=full)

    with pytest.raises(FLError, match="cannot write .*no space left"):
        File.load(BASE).save(FullDisk(tmp_path) / "song.flp")
    assert not list(tmp_path.iterdir())
    (tmp_path / "file").touch()
    with pytest.raises(FLError, match="cannot write"):
        File.load(BASE).save(tmp_path / "file" / "song.flp")


def test_nothing_is_ever_replaced(written, tmp_path):
    path, _ = written()
    before = path.read_bytes()
    with pytest.raises(FLError, match="already exists"):
        flp.write(path, **song())
    with pytest.raises(FLError, match="already exists"):
        flp.solo(path, path, 3, 12)
    assert path.read_bytes() == before


def notes(path):
    """(pattern, channel) of every note."""
    result, pattern = [], 0
    for kind, value in File.load(path).events:
        if kind == flp.PATTERN:
            (pattern,) = struct.unpack("<H", value)
        elif kind == flp.NOTES:
            result += [(pattern, struct.unpack_from("<H", value, at + 6)[0]) for at in range(0, len(value), 24)]
    return result


def with_audio_clip(channel, track=7):
    """A change for `changed`: an audio clip lies in the Playlist itself, without a pattern."""
    clip = flp._clip(99, 0, channel, 384, track, None)
    return lambda events: [(k, v + clip) if k == flp.PLAYLIST else (k, v) for k, v in events]


def test_solo_leaves_one_channel_its_notes_and_all_automation(written, tmp_path):
    path, _ = written()
    assert flp.instruments(path) == {3: "Bass", 4: "Lead"}
    flp.solo(path, tmp_path / "solo.flp", 3, 12)
    assert notes(path) == [(1, 3), (1, 4), (1, 3), (2, 4)] and notes(tmp_path / "solo.flp") == [(1, 3), (1, 3)]
    kinds = [kind for kind, _ in File.load(tmp_path / "solo.flp").events]
    assert kinds[: kinds.index(flp.CHANNEL)].count(flp.PATTERN) == kinds.count(flp.NOTES) == 1
    # Nothing but notes may differ before the mixer: effects must hear the channel as loud as ever.
    assert Parts.of(File.load(tmp_path / "solo.flp")).channels == Parts.of(File.load(path)).channels
    assert playlist(tmp_path / "solo.flp") == playlist(path) and links(tmp_path / "solo.flp") == links(path)
    assert decibels(controls(tmp_path / "solo.flp")[0x1FC0, 0x7000]) == pytest.approx(-12, abs=0.01)
    assert master_effects(tmp_path / "solo.flp") == []


def test_solo_of_an_audio_clip(written, changed, tmp_path):
    path = changed(written()[0], with_audio_clip(0))
    assert flp.instruments(path) == {0: "Channel 1", 3: "Bass", 4: "Lead"}
    for index, items in ((0, {0}), (3, set())):
        output = tmp_path / f"solo {index}.flp"
        flp.solo(path, output, index, 0)
        assert {channel for _, channel in notes(output)} == {index} - {0}
        channels = named(path)
        chains = {channels[name][0] for name in ("kick chain", "Lead opens")}
        assert {clip[1] for clip in playlist(output)} == {flp.PATTERN_CLIP + 1, flp.PATTERN_CLIP + 2} | chains | items


def test_solo_plays_the_song_past_whatever_the_master_does(written, changed, tmp_path):
    path, _ = written()
    tone = {(parameter, 0x7000): 3000 for parameter in (0x1FC0, 0x1FC1, 0x1FC2, 0x1FD0, 0x1FD1, 0x1FD2)}
    mixer = with_controls({**tone, (0, 0x4000): 3000, (0x1FC0, 0x7040): 3000})
    busy = changed(path, mixer, lambda raw: raw.replace(b"\x43\x01\x00\x09\x01", b"\x43\x02\x00\x09\x00"))
    busy = changed(busy, with_controls({(0x1FC0, 0x7000): 12800, (0x1FD1, 0x7000): 500, (7, 4): 1}, flp.START))
    clip = named(path)["kick chain"][0]
    for parameter, place in (*tone, (0, 0x4000), (0x1FC0, 0x7040)):
        busy = changed(busy, with_link(clip, parameter, place))
    flp.solo(busy, tmp_path / "solo.flp", 3, 12)
    mixer, start = controls(tmp_path / "solo.flp"), controls(tmp_path / "solo.flp", flp.START)
    assert all(mixer[key] == 0 for key in tone if key[0] != 0x1FC0)
    assert mixer[0, 0x4000] == 12800 and mixer[0x1FC0, 0x7040] == 3000
    assert decibels(mixer[0x1FC0, 0x7000]) == decibels(start[0x1FC0, 0x7000]) == pytest.approx(-12, abs=0.01)
    assert (start[0x1FD1, 0x7000], start[7, 4]) == (0, 1)
    assert sorted(links(tmp_path / "solo.flp")) == sorted([*links(path), (clip, 0x1FC0, 0x7040)])
    assert (song_mode(busy), song_mode(tmp_path / "solo.flp")) == (False, True)
    assert re.search(rb"\x9c(....)\x43", File.load(tmp_path / "solo.flp").raw, re.DOTALL)[1] == struct.pack("<I", 107500)


def mixer(path):
    """Name, targets and effects (slot, name, state) of every mixer track, as they lie in the file."""
    rest, result = Parts.of(File.load(path)).rest, []
    for number, place in enumerate(flp._inserts(rest)):
        found = []
        for slot, (begin, end) in enumerate(place.slots):
            if begin < end:
                assert struct.unpack_from("<II", flp._get(rest[begin:end], flp.PLACE)) == (number, slot)
                found.append((slot, flp._words(rest[begin][1]), flp._get(rest[begin:end], flp.PLUGIN)))
        targets = [to for to, on in enumerate(rest[place.routes][1]) if on]
        result.append((flp._words(rest[place.name][1]) if place.name else None, targets, found))
    return result


CEILING = {"plugin": "fruity limiter", "settings": {"Ceiling": "-6 dB"}}
SOFT = {"plugin": "Fruity Soft Clipper", "mix": 0.25, "on": False}


def test_inserts_get_names_levels_sends_and_effects(written):
    path, _ = written(
        inserts=[
            {"insert": 40, "name": "SPACE", "effects": [{"plugin": "Fruity Reeverb 2", "settings": {"Dry level": 0}}]},
            {"insert": 30, "name": "PAD", "volume_db": -6, "pan": -0.5, "sends": {"40": -12}, "effects": [CEILING, SOFT]},
            {"insert": 31, "to_master": False, "sends": {30: 0}},
            {"insert": 0, "effects": [CEILING]},
        ]
    )
    before, after = mixer(written()[0]), mixer(path)
    assert [name for name, *_ in after[30:32]] == ["PAD", None] and after[40][0] == "SPACE"
    assert [after[n][1] for n in (30, 31, 40)] == [[0, 40], [30], [0]]
    limited = effects.state("Fruity Limiter", {"Ceiling": "-6 dB"})
    assert after[30][2] == [(0, "Fruity Limiter", limited), (1, flp.CLIPPER, effects.state(flp.CLIPPER))]
    # The clipper of the master goes behind what is asked for there.
    assert [(slot, name) for slot, name, _ in after[0][2]] == [(0, "Fruity Limiter"), (1, flp.CLIPPER)]
    for number in set(range(len(after))) - {0, 30, 31, 40}:
        assert after[number] == before[number]

    values, place = controls(path), 0x7000 + (30 << 6)
    assert decibels(values[0x1FC0, place]) == pytest.approx(-6, abs=0.01) and values[0x1FC1, place] == -3200
    assert decibels(values[0x2000 + 40, place]) == pytest.approx(-12, abs=0.01)
    assert [values[0x1F01, place + slot] for slot in (0, 1)] == [12800, 3200]
    assert [values[0x1F00, place + slot] for slot in (0, 1)] == [1, 0]


def test_effects_take_the_free_slots_of_the_base(written, tmp_path):
    first, summary = written(inserts=[{"insert": 2, "effects": [CEILING]}])
    ducking = {slot: "Fruity Balance" for slot in (8, 9, 10)}
    assert summary["inserts"] == [{"insert": 2, "name": "BASS\u20061", "slots": {1: "Fruity Limiter"} | ducking, "sends_to": [0]}]
    again = flp.write(tmp_path / "next.flp", **following(base=first, inserts=[{"insert": 2, "effects": [SOFT]}]))
    assert again["inserts"][0]["slots"] == {1: "Fruity Limiter", 2: flp.CLIPPER} | ducking


DUCK = CEILING | {"sidechain": 11}


def heard(path, number, slot=0):
    """The insert that the effect in a slot listens to."""
    tracks = mixer(path)
    state = next(state for at, _, state in tracks[number][2] if at == slot)
    place = struct.unpack_from("<I", state, effects.SIDECHAIN["Fruity Limiter"])[0]
    return [i for i, (_, targets, _) in enumerate(tracks) if number in targets][place - 1]


def test_a_sidechain_is_a_silent_send_that_the_effect_listens_to(written):
    path, _ = written(inserts=[{"insert": 30, "effects": [DUCK]}, {"insert": 5, "sends": {30: -3}}])
    assert mixer(path)[11][1] == [0, 30] and controls(path)[0x2000 + 30, 0x7000 + (11 << 6)] == 0
    assert heard(path, 30) == 11


def test_a_sidechain_of_the_base_stays_with_its_insert(written, tmp_path):
    first, _ = written(inserts=[{"insert": 30, "effects": [DUCK]}])
    more = [{"insert": 5, "sends": {30: -3}}, {"insert": 30, "effects": [CEILING | {"sidechain": 7}]}]
    flp.write(tmp_path / "next.flp", **following(base=first, inserts=more))
    assert (heard(tmp_path / "next.flp", 30), heard(tmp_path / "next.flp", 30, 1)) == (11, 7)


def test_a_sidechain_on_the_master(written, tmp_path):
    """Whatever the order in which the inserts are named."""
    ducked, apart = {"insert": 0, "effects": [DUCK]}, {"insert": 11, "to_master": False, "sends": {3: 0}}
    for inserts in ([ducked, apart], [apart, ducked]):
        path, _ = written(inserts=inserts)
        assert heard(path, 0) == 11 and mixer(path)[11][1] == [0, 3]
        assert controls(path)[0x2000, 0x7000 + (11 << 6)] == 0
    first, _ = written(inserts=[ducked])
    with pytest.raises(FLError, match="Fruity Limiter on insert 0 of the base listens to insert 11; let that send there"):
        flp.write(tmp_path / "next.flp", **following(base=first, inserts=[apart]))


def test_an_insert_goes_back_to_the_master(written, tmp_path):
    first, _ = written(inserts=[{"insert": 30, "to_master": False, "sends": {31: 0}}])
    flp.write(tmp_path / "next.flp", **following(base=first, inserts=[{"insert": 30, "to_master": True}]))
    assert mixer(tmp_path / "next.flp")[30][1] == [0, 31]


def test_what_is_null_was_not_asked_for(written):
    nothing = dict.fromkeys(("name", "volume_db", "pan", "effects", "sends", "to_master"))
    effect = {"plugin": flp.CLIPPER} | dict.fromkeys(("preset", "settings", "mix", "on", "sidechain"))
    assert mixer(written(inserts=[{"insert": 30, **nothing}])[0]) == mixer(written()[0])
    path, _ = written(inserts=[{"insert": 30, "effects": [effect]}])
    assert controls(path)[0x1F00, 0x7000 + (30 << 6)] == 1


def test_an_automated_fader_starts_where_it_is_put(written, changed, tmp_path):
    place = 0x7000 + (30 << 6)
    record = struct.pack("<IHHi", 0, flp.VOLUME, place, 12800)
    base = changed(written()[0], lambda events: [(k, v + record if k == flp.START else v) for k, v in events])
    flp.write(tmp_path / "next.flp", **following(base=base, inserts=[{"insert": 30, "volume_db": -6}]))
    for kind in (flp.START, flp.MIXER):
        assert decibels(controls(tmp_path / "next.flp", kind)[flp.VOLUME, place]) == pytest.approx(-6, abs=0.01)


def test_a_mixer_without_records_of_a_slot(written, changed, tmp_path):
    place = 0x7000 + (30 << 6)

    def without(events):
        rows = [r for r in struct.iter_unpack("<IHHi", flp._get(events, flp.MIXER)) if r[2] != place or r[1] >> 8 != 0x1F]
        return [(k, b"".join(struct.pack("<IHHi", *r) for r in rows) if k == flp.MIXER else v) for k, v in events]

    base = changed(written()[0], without)
    assert (0x1F00, place) not in controls(base)
    flp.write(tmp_path / "next.flp", **following(base=base, inserts=[{"insert": 30, "effects": [SOFT]}]))
    assert [controls(tmp_path / "next.flp")[kind, place] for kind in (0x1F00, 0x1F01)] == [0, 3200]


@pytest.mark.parametrize(
    ("inserts", "message"),
    [
        ([{"name": "A"}], "an insert lacks insert"),
        ([{"insert": 400}], "the insert must be a whole number from 0 to"),
        ([{"insert": 30}, {"insert": 30}], "insert 30 is given twice"),
        ([{"insert": 30, "pan": 2}], "pan of insert 30 goes from -1 to 1"),
        ([{"insert": 30, "volume_db": 12}], "volume_db of insert 30 is a number of dB up to 5.6, not 12"),
        ([{"insert": 30, "sends": {31: 0}}, {"insert": 31, "sends": {30: 0}}], "the sound of insert 30 would come back to it"),
        ([{"insert": 30, "effects": [SOFT] * 11}], "insert 30 has only 10 free effect slots, not 11"),
        ([{"insert": 30, "effects": [SOFT | {"mix": 50}]}], "the mix of Fruity Soft Clipper goes from 0 to 1, not 50"),
        ([{"insert": 30, "effects": [SOFT | {"on": "false"}]}], "on of Fruity Soft Clipper is true or false, not 'false'"),
        ([{"insert": 30, "effects": [SOFT | {"sidechain": 11}]}], "Fruity Soft Clipper cannot take a sidechain"),
        ([{"insert": 30, "effects": [{"plugin": "Serum 2 FX"}]}], "there is no effect 'Serum 2 FX'"),
        ([{"insert": 30, "effects": [{"plugin": flp.CLIPPER, "settings": ["x"]}]}], "the settings of Fruity Soft Clipper are"),
        ([{"insert": 30, "effects": "reverb"}], "an effect on insert 30 must be an object"),
        ([{"insert": 30, "sends": {"REVERB": -6}}], "the target of a send of insert 30 must be a whole number .* not 'REVERB'"),
        ([{"insert": 30, "sends": {"40": None}}], "the send from 30 to 40 is a number of dB up to 5.6, not None"),
        ([{"insert": 30, "sends": [40]}], "the sends of insert 30 look like"),
        ([{"insert": 30, "pan": "left"}], "pan of insert 30 goes from -1 to 1, not 'left'"),
        ([{"insert": 0, "sends": {"40": 0}}], "insert 0 is the master, which sends nowhere"),
        ([{"insert": 0, "effects": [{"plugin": "soft clipper"}]}], "gets a Fruity Soft Clipper from inserts and from master"),
    ],
)
def test_mistakes_in_inserts(tmp_path, inserts, message):
    with pytest.raises(FLError, match=message):
        flp.write(tmp_path / "song.flp", **song(inserts=inserts))
    assert not list(tmp_path.iterdir())


def test_a_mixer_of_another_form_is_refused(written, changed, tmp_path):
    path, _ = written()
    for value, message in ((b"", "no master fader"), (bytes(13), "a form this tool does not know")):
        broken = changed(path, lambda events: [(k, value if k == flp.MIXER else v) for k, v in events])
        with pytest.raises(FLError, match=message):
            flp.solo(broken, tmp_path / "solo.flp", 3, 12)
    for kind in (flp.PLAYLIST, flp.NOTES):
        longer = changed(path, lambda events: [(k, v + b"\0" if k == kind else v) for k, v in events])
        with pytest.raises(FLError, match="of a form this tool does not know"):
            flp.instruments(longer)


def test_channels_without_a_name(written, changed):
    path, _ = written()
    sample = flp._text("%FLStudioFactoryData%\\Drums\\Clap 3.wav")
    nameless = changed(path, with_channel(path, "Bass", NAME=None))
    assert flp.instruments(nameless) == {3: "Channel 4", 4: "Lead"}

    def sampler(events):
        at = next(i for i, event in enumerate(events) if event == (flp.CHANNEL, b"\3\0"))
        return [*events[: at + 1], (flp.SAMPLE, sample), *events[at + 1 :]]

    assert flp.instruments(changed(nameless, sampler)) == {3: "Clap 3", 4: "Lead"}


def test_channels_that_are_off_or_unused_are_no_instruments(written, changed):
    path, _ = written(clips=[{"pattern": "Lead only", "track": 1, "bar": 1}])
    assert flp.instruments(path) == {4: "Lead"}
    off = changed(path, with_channel(path, "Lead", CHANNEL_ON=b"\0"))
    assert flp.instruments(off) == {}
    # One that automation switches may just have been saved in a pause.
    assert flp.instruments(changed(off, with_link(1, 7, 3))) == {}
    assert flp.instruments(changed(off, with_link(1, 7, 4))) == {4: "Lead"}


def test_channels_on_muted_playlist_tracks_are_no_instruments(written, changed):
    path, _ = written()
    assert flp.instruments(changed(path, with_muted_tracks(3))) == {4: "Lead"}
    assert flp.instruments(changed(path, with_muted_tracks(3, 24))) == {}


def with_muted_tracks(*tracks):
    def change(events):
        wanted = {struct.pack("<I", track) for track in tracks}
        return [(k, v[:12] + b"\0" + v[13:] if k == flp.TRACK and v[:4] in wanted else v) for k, v in events]

    return change


def test_instruments_of_one_name_are_told_apart(written, changed):
    path, _ = written()
    assert flp.instruments(changed(path, with_channel(path, "Lead", NAME=flp._text("Bass")))) == {3: "Bass", 4: "Bass (5)"}


def test_clips_notes_and_curves_look_as_if_fl_wrote_them():
    """The bytes are from projects saved by FL 26.1.3."""
    rest = "00000000000000000000000000000000000000000000803f0000000000000000000000000000f03f00000000ffffffff0000000000000000"
    pattern = "003000000050045000180000f0010000780040004064808000000000001800001300000" + rest[7:]
    assert flp._clip(19, 12288, 20484, 6144, 4, 0).hex() == pattern
    automation = "000000000050020080010000e50100007800400040648080000080bf000080bf0100000" + rest[7:]
    assert flp._clip(1, 0, 2, 384, 15, None).hex() == automation
    assert flp._rows("", [[60, 0, 1 / 16, 100 / 128]], 0, 4, 96)[0][2].hex() == "0000000000400000060000003c0000007800400040648080"
    block = named(BASE)["kick chain"][1]
    before = flp._get(block, flp.CURVE)
    flp._with_points(block, [(0, struct.unpack_from("<d", before, 29)[0]), (4, struct.unpack_from("<d", before, 53)[0])])
    assert flp._get(block, flp.CURVE) == before


def test_a_link_to_a_macro_looks_as_if_fl_made_it(written):
    # One that FL made, for clip 25 and parameter 103 of channel 0: 0000 1900 00000000 6780 0000 08000000 d5010000
    link = [value for kind, value in File.load(written()[0]).events if kind == flp.LINK][-1]
    assert link.hex(" ", 2) == "0000 0500 0000 0000 b981 0400 0800 0000 d501 0000"


CLIP = {"pattern": "Both", "track": 1, "bar": 1}
BEAT = {"name": "P", "bars": 1, "notes": {"Bass": [[60, 0, 1]]}}
TURN = {"name": "A", "channel": "Bass", "macro": 1, "track": 1, "points": [[1, 0], [2, 1]]}
CHAIN = {"name": "kick chain", "track": 1, "points": [[1, 0], [2, 1]]}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"tempo": 5}, "tempo"),
        ({"channels": []}, "at least one channel"),
        ({"patterns": [{"name": "P", "bars": 1, "notes": {"Drums": []}}], "clips": []}, "no channel is named 'Drums'"),
        ({"patterns": [{"name": "P", "bars": 1, "notes": {"Bass": [[60, 4, 1]]}}], "clips": []}, "does not lie within"),
        ({"patterns": [{"name": "P", "bars": 1, "notes": {"Bass": [[60, 0]]}}], "clips": []}, "a note is"),
        ({"clips": [CLIP | {"pattern": "Solo"}]}, "wants the pattern 'Solo'"),
        ({"clips": [CLIP | {"track": 0}]}, "Playlist track"),
        ({"clips": [CLIP | {"bar": 0}]}, "bars count from 1"),
        ({"clips": [CLIP | {"bar": 9, "bars": 4}]}, "at bar 9: it must lie within the 2 bars of its pattern"),
        ({"clips": [CLIP | {"bar": 9, "offset_bars": 2}]}, "must lie within"),
        ({"clips": [CLIP | {"times": 1.5}]}, "whole number from 1 to 1000, not 1.5"),
        ({"clips": [CLIP | {"bar": 3e8}]}, "a clip has a value that does not fit"),
        ({"clips": [CLIP, CLIP | {"length": 1}]}, "clip 2 takes bar, bars, offset_bars, pattern, times, track, not length"),
        ({"clips": [{"pattern": "Both", "bar": 1}]}, "clip 1 lacks track"),
        ({"clips": [CLIP | {"bars": 0.001}]}, "must lie within"),
        ({"clips": [CLIP | {"bar": float("inf")}]}, "at bar inf has a value that does not fit"),
        ({"patterns": [BEAT | {"color": "red"}], "clips": []}, "the color of pattern 'P' must look like #B33C4D, not 'red'"),
        ({"patterns": [BEAT | {"notes": {"Bass": [[60, 3.999, 1]]}}], "clips": []}, "does not lie within"),
        ({"patterns": [BEAT | {"notes": {"Bass": [[60, 0, 1, 0.8, 0.5]]}}], "clips": []}, "a note is"),
        ({"patterns": [BEAT | {"notes": {"Bass": [[60, 0, 1]] * 20_001}}], "clips": []}, "20001 notes are too many"),
        ({"patterns": [BEAT | {"swing": 1}], "clips": []}, "pattern 1 takes bars, color, name, notes, not swing"),
        ({"patterns": [BEAT | {"notes": {"Bass": [[60, 0, 1, 100]]}}], "clips": []}, "velocity"),
        ({"patterns": [BEAT | {"notes": {"Bass": [{"pitch": 60, "start": 0, "length": 1}]}}], "clips": []}, "a note is"),
        ({"patterns": [BEAT | {"notes": {"Bass": [["H5", 0, 1]]}}], "clips": []}, "pattern 'P': 'H5' is not a note"),
        ({"patterns": [BEAT | {"notes": [[60, 0, 1]]}], "clips": []}, "pattern 'P' has a value that does not fit"),
        ({"automation": [TURN | {"macro": 9}]}, "macro of automation 'A' must be a whole number from 1 to 8"),
        ({"automation": [TURN, TURN | {"value": 1}]}, "automation 2 takes .* not value"),
        ({"automation": [TURN | {"channel": ["Bass", "Lead"]}]}, "automation 1 has a value that does not fit"),
        ({"automation": [TURN | {"points": [[1, 0], [float("inf"), 1]]}]}, "automation 1 has a value that does not fit"),
        ({"automation": [TURN | {"points": [[1, 0], [float("nan"), 1]]}]}, "automation 1 has a value that does not fit"),
        ({"automation": [TURN | {"channel": "Drums"}]}, "no new channel is named 'Drums'; there are Bass, Lead"),
        ({"automation": [CHAIN | {"name": "A"}]}, "clip of the base project: .*kick chain"),
        ({"automation": [CHAIN, CHAIN | {"track": 2}]}, "appears twice"),
        ({"automation": [CHAIN | {"points": [[2, 0], [1, 1]]}]}, "in order"),
        ({"master": {"threshold": 0}}, "threshold"),
        ({"master": {"threshold": 0.5, "drive": 2}}, "master takes output_db, threshold, not drive"),
        ({"tracks": {0: "None"}}, "number of a Playlist track"),
    ],
)
def test_mistakes_are_explained_and_leave_no_file(tmp_path, changes, message):
    with pytest.raises(FLError, match=message):
        flp.write(tmp_path / "song.flp", **song(**changes))
    assert not list(tmp_path.iterdir())


def test_the_tool_builds_sounds_and_names_what_is_wrong(tmp_path):
    def asked(**channel):
        channels = [{"name": "Solo", "sound": {"osc_a": {"volume": 0.5}}, **channel}]
        return server.fl_write_project(str(tmp_path / "song.flp"), 120, channels, [], [])

    for channel, message in (
        ({"sound": None}, "channel 'Solo': give a preset, a sound or both"),
        ({"sound": [1]}, "channel 'Solo': sound must be an object"),
        ({"sound": {"osc_z": {}}}, "channel 'Solo': .*osc_z"),
        ({"sound": {"osc_a": {"wavetable": 5}}}, "channel 'Solo': osc_a has a value of the wrong kind"),
        ({"sound": {"osc_a": {"route": ["filter1"]}}}, "channel 'Solo': osc_a has a value of the wrong kind"),
        ({"sound": {"fx": 5}}, "channel 'Solo': fx has a value of the wrong kind"),
        ({"sound": {"mods": [{"from": ["lfo1"], "to": "filter1.cutoff", "amount": 5}]}}, "mods has a value of the wrong kind"),
        ({"preset": 5}, "channel 'Solo': 0 presets are named '5'"),
        ({"name": None}, "the name is empty"),
        ({"pan": 0}, "channel 1 takes .* not pan"),
    ):
        with pytest.raises(ToolError, match=message):
            asked(**channel)
    assert not list(tmp_path.iterdir())
    assert asked()["channels"] == [{"number": 4, "name": "Solo", "fader_db": 0.0}]
    assert states(named(tmp_path / "song.flp")["Solo"][1])[1][1]["presetName"] == "Solo"
    output = tmp_path / "next.flp"
    server.fl_write_project(
        str(output), 99, [{"name": "Two", "sound": {"osc_a": {"volume": 0.5}}}],
        [{"name": "P", "bars": 1, "notes": {"Two": [[60, 0, 1]]}}], [{"pattern": "P", "track": 2, "bar": 1}],
        [{"name": "A", "channel": "Two", "macro": 1, "track": 3, "points": [[1, 0], [2, 1]]}], {2: "Pads"},
        {"threshold": 0.5}, str(tmp_path / "song.flp"), [{"insert": 30, "name": "BUS"}],
    )
    assert mixer(output)[30][0] == "BUS"
    assert list(named(output)) == ["", "kick chain", "snare chain", "Solo", "Two", "A"]
    assert master_effects(output) == [(flp.CLIPPER, struct.pack("<II", 64, 128))]
    assert flp._text("Pads") in [value for kind, value in File.load(output).events if kind == flp.TRACK_NAME]


@pytest.mark.parametrize(
    ("channel", "message"),
    [
        ({"name": "kick chain"}, "of the base project"),
        ({"name": ""}, "the name is empty"),
        ({"insert": 2.5}, "insert of channel 'Solo' must be a whole number"),
        ({"insert": 126}, "from 0 to 125"),
        ({"volume_db": None}, "channel 'Solo' has a value that does not fit"),
    ],
)
def test_mistakes_in_a_channel(tmp_path, channel, message):
    channels = [{"name": "Solo", "preset": sound("Solo"), **channel}]
    with pytest.raises(FLError, match=message):
        flp.write(tmp_path / "song.flp", **song(channels=channels, patterns=[], clips=[], automation=None))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("tempo", [69.869, 135.405])
def test_tempos_that_hold_the_mark_of_the_first_event(written, tempo):
    path, result = written(tempo=tempo)
    assert b"\xed\x10" in struct.pack("<I", round(tempo * 1000)) + b"\x43"
    assert flp.instruments(path) == {3: "Bass", 4: "Lead"} and result["notes"] == 4


def test_a_long_comment_does_not_make_a_project_old(tmp_path):
    data = BASE.read_bytes()
    raw = File.load(BASE).raw
    path = tmp_path / "talkative.flp"
    words = flp._text("about this song " * 200)
    longer = raw + bytes([195, len(words) & 127 | 128, len(words) >> 7]) + words
    body = longer + data[22 + len(raw) :]
    path.write_bytes(data[:18] + struct.pack("<I", len(body)) + body)
    assert File.load(path).events == File.load(BASE).events


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lambda data: data.replace(b"26.1.3.5336", b"25.1.3.5336"), "older FL Studio"),
        (lambda data: data[:-7], "damaged"),
        (lambda data: b"RIFF" + data[4:], "not an FL Studio project"),
    ],
)
def test_other_files_are_refused(tmp_path, damage, message):
    path = tmp_path / "other.flp"
    path.write_bytes(damage(BASE.read_bytes()))
    with pytest.raises(FLError, match=message):
        File.load(path)


@pytest.fixture
def fl(monkeypatch, tmp_path):
    """FL as far as stems need it: a tone as loud as whoever plays and the master, in 16 bits."""
    rendered = []

    def play(project, timeout):
        assert timeout == 60 and song_mode(project)
        blocks = Parts.of(File.load(project)).channels
        switched = {place for _, parameter, place in links(project) if parameter == 7}
        # Automation that switches a channel on does so whatever the file says.
        (index,) = {
            channel for _, channel in notes(project)
            if flp._get(blocks[channel], flp.CHANNEL_ON) == b"\1" or channel in switched
        }
        name = flp._words(flp._get(blocks[index], flp.NAME))
        rendered.append((name, sorted(p.name for p in project.parent.iterdir())))
        start = controls(project, flp.START)
        master = start.get((0x1FC0, 0x7000), controls(project)[0x1FC0, 0x7000])
        fader = struct.unpack_from("<I", flp._get(blocks[index], flp.LEVELS), 4)[0]
        level = {"Bass": 4.0, "Lead": 10.0, "Hush": 0.0}[name] * 10 ** ((decibels(fader) + 3.01 + decibels(master)) / 20)
        output = tmp_path / f"fl {len(rendered)}.wav"
        sf.write(output, np.clip(level * np.sin(np.arange(4410) / 10), -1, 1), 44100, subtype="PCM_16")
        return output

    monkeypatch.setattr(render, "render", play)
    monkeypatch.setattr(render, "OUTPUT", tmp_path / "out")
    return rendered


def test_stems_come_at_their_own_level_even_above_full_scale(written, fl, tmp_path):
    path, _ = written()
    (tmp_path / "kick sample.wav").touch()
    result = render.stems(path, None, 60)
    assert [stem["channel"] for stem in result] == ["Bass", "Lead"]
    bass, lead = (np.abs(sf.read(stem["file"])[0]).max() for stem in result)
    assert bass == pytest.approx(4 * 10 ** (-6.17 / 20), rel=0.01)
    assert lead == pytest.approx(10 * 10 ** (2 / 20), rel=0.01)
    assert result[1]["peak_dbfs"] == pytest.approx(22, abs=0.1)
    # The loud one needed a second try; samples beside the project stay within reach.
    assert [name for name, _ in fl] == ["Bass", "Lead", "Lead"]
    assert all("kick sample.wav" in beside for _, beside in fl)
    assert path.read_bytes() and not list(tmp_path.glob("fl *.wav"))


def test_stems_hold_one_channel_even_if_automation_switches_the_others_on(written, changed, fl):
    path, _ = written()
    busy = changed(changed(path, with_link(1, 7, 3)), with_controls({(0x1FC0, 0x7000): 12800}, flp.START))
    levels = [stem["peak_dbfs"] for stem in render.stems(busy, None, 60)]
    assert levels == [stem["peak_dbfs"] for stem in render.stems(path, None, 60)] == pytest.approx([5.9, 22], abs=0.1)


def test_silent_stems_are_named_and_not_written(written, changed, fl, tmp_path):
    path, _ = written()
    hushed = changed(path, with_channel(path, "Bass", NAME=flp._text("Hush")))
    silent, lead = render.stems(hushed, None, 60)
    assert silent == {"channel": "Hush", "silent": True} and lead["channel"] == "Lead"
    assert [file.name for file in (tmp_path / "out").rglob("*.wav")] == ["Lead 5.wav"]


def test_the_tool_passes_on_what_it_was_asked(written, fl, monkeypatch):
    monkeypatch.setattr(server._studio.bridge, "exclusive", nullcontext)
    path, _ = written()
    assert [stem["channel"] for stem in server.fl_render_stems(str(path), ["Lead"], 1)["stems"]] == ["Lead"]


def test_stems_of_quiet_channels_come_out_quiet(written, fl):
    quiet = [{"name": "Bass", "preset": sound("NR Bass"), "volume_db": -20}]
    beat = [{"name": "P", "bars": 1, "notes": {"Bass": [[60, 0, 1]]}}]
    path, _ = written(channels=quiet, patterns=beat, clips=[CLIP | {"pattern": "P"}], automation=None)
    (stem,) = render.stems(path, None, 60)
    assert np.abs(sf.read(stem["file"])[0]).max() == pytest.approx(0.4, rel=0.01)


def test_stems_of_some_channels(written, fl):
    path, _ = written()
    assert [stem["channel"] for stem in render.stems(path, ["Lead"], 60)] == ["Lead"]
    with pytest.raises(FLError, match="no channel named Drums plays; there are Bass, Lead"):
        render.stems(path, ["Drums"], 60)


def test_stems_of_a_project_in_which_nothing_plays(written, fl, tmp_path):
    path, _ = written(clips=[], automation=None)
    with pytest.raises(FLError, match="no channel plays"):
        render.stems(path, None, 60)
    assert not (tmp_path / "out").exists()


def test_stems_finished_before_a_failure_are_named(written, fl, tmp_path, monkeypatch):
    path, _ = written()
    play = render.render

    def then_break(project, timeout):
        if fl:
            raise FLError("FL Studio did not finish.")
        return play(project, timeout)

    monkeypatch.setattr(render, "render", then_break)
    with pytest.raises(FLError, match="^Lead: FL Studio did not finish. Finished before that: Bass: .*/Bass 4.wav$"):
        render.stems(path, None, 60)
    assert [file.name for file in (tmp_path / "out").rglob("*.wav")] == ["Bass 4.wav"]


def test_a_channel_too_loud_for_any_file_is_refused(written, fl, tmp_path, monkeypatch):
    path, _ = written()
    monkeypatch.setattr(render, "HEADROOM", 3.0)
    with pytest.raises(FLError, match="exceeds full scale by more than 6 dB"):
        render.stems(path, ["Lead"], 60)
