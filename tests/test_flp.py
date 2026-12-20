"""Projects written by flp.py, taken apart again byte by byte. FL itself is not started."""

import re
import struct

import numpy as np
import pytest
import soundfile as sf

from ai_fl.fl import flp, render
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


def named(path):
    return {flp._words(flp._get(b, flp.NAME) or b""): (i, b) for i, b in enumerate(Parts.of(File.load(path)).channels)}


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
    assert added + flp.fader_db(flp._level(channels["Lead"][1])) == pytest.approx(15, abs=0.05)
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
    events, names, number = File.load(written()[0]).events, {}, 0
    for kind, value in events:
        if kind == flp.TRACK:
            (number,) = struct.unpack_from("<I", value)
        elif kind == flp.TRACK_NAME:
            assert number not in names
            names[number] = flp._words(value)
    assert (names[3], names[24]) == ("Bass line", "Бас") and names[11] == "KICK"


def test_a_written_project_can_be_the_next_base(written, tmp_path):
    first, _ = written()
    result = flp.write(tmp_path / "second.flp", **song(base=first, automation=None))
    assert [c["name"] for c in result["channels"]] == ["Bass", "Lead", "Lead"]
    assert (result["patterns"], result["clips"]) == (2, 4)


def test_nothing_is_ever_replaced(written, tmp_path):
    path, _ = written()
    before = path.read_bytes()
    with pytest.raises(FLError, match="already exists"):
        flp.write(path, **song())
    with pytest.raises(FLError, match="already exists"):
        flp.solo(path, path, 3, 12)
    assert path.read_bytes() == before


def test_solo_leaves_one_instrument_and_all_automation(written, tmp_path):
    path, _ = written()
    assert flp.instruments(path) == {3: "Bass", 4: "Lead"}
    flp.solo(path, tmp_path / "solo.flp", 3, 12)
    channels = named(tmp_path / "solo.flp")
    assert {name: flp._get(block, flp.CHANNEL_ON) for name, (_, block) in channels.items()} == {
        "": b"\0", "kick chain": b"\1", "snare chain": b"\1", "Bass": b"\1", "Lead": b"\0", "Lead opens": b"\1"
    }
    assert flp.fader_db(flp._level(channels["Bass"][1])) == pytest.approx(-18.17, abs=0.05)
    assert master_effects(tmp_path / "solo.flp") == []
    assert playlist(tmp_path / "solo.flp") == playlist(path)
    assert [e for e in File.load(path).events if e[0] == flp.NOTES] == [
        e for e in File.load(tmp_path / "solo.flp").events if e[0] == flp.NOTES
    ]


CLIP = {"pattern": "Both", "track": 1, "bar": 1}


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
        ({"automation": [{"name": "A", "channel": "Bass", "macro": 9, "track": 1, "points": [[1, 0], [2, 1]]}]}, "macro from 1"),
        ({"automation": [{"name": "A", "track": 1, "points": [[1, 0], [2, 1]]}]}, "clip of the base"),
        ({"automation": [{"name": "kick chain", "track": 1, "points": [[2, 0], [1, 1]]}]}, "in order"),
        ({"master": {"threshold": 0}}, "threshold"),
    ],
)
def test_mistakes_are_explained_and_leave_no_file(tmp_path, changes, message):
    with pytest.raises(FLError, match=message):
        flp.write(tmp_path / "song.flp", **song(**changes))
    assert not list(tmp_path.iterdir())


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
    """FL as far as stems need it: a tone as loud as the one fader that is on, in 16 bits."""
    rendered = []

    def play(project, timeout):
        blocks = Parts.of(File.load(project)).channels
        on = [b for b in blocks if flp._get(b, flp.PLUGIN) and flp._get(b, flp.CHANNEL_ON) == b"\1"]
        rendered.append((flp._words(flp._get(on[0], flp.NAME)), sorted(p.name for p in project.parent.iterdir())))
        assert len(on) == 1
        level = {"Bass": 4.0, "Lead": 10.0}[rendered[-1][0]] * 10 ** (flp.fader_db(flp._level(on[0])) / 20)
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


def test_stems_of_some_channels(written, fl):
    path, _ = written()
    assert [stem["channel"] for stem in render.stems(path, ["Lead"], 60)] == ["Lead"]
    with pytest.raises(FLError, match="no instrument is named Drums; there are Bass, Lead"):
        render.stems(path, ["Drums"], 60)
