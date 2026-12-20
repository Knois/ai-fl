"""The states of FL's effects, from the table that learn.py read out of FL. FL itself is not needed."""

import struct

import pytest

from ai_fl.fl import effects
from ai_fl.fl.bridge import FLError
from ai_fl.fl.knobs import readings


def shown(name, state):
    """What the knobs show in a state, read at the nearest position that the table holds."""
    result = {}
    for knob in effects.table()["effects"][name]["knobs"]:
        place = effects._position(state, knob)
        result[knob[0]] = min(effects._scale(name, knob).points, key=lambda point: abs(point[0] - place))[1]
    return result


def preset(state, *others):
    """A preset file as FL writes it, the state among other events."""
    events = b"\xc7\x06Limit\0" + b"".join(others) + bytes([effects.STATE, len(state) | 128, len(state) >> 7]) + state
    return b"FLhd" + struct.pack("<IHHH", 6, 0x30, 1, 96) + b"FLdt" + struct.pack("<I", len(events)) + events


@pytest.fixture
def library(monkeypatch, tmp_path):
    """A folder of presets in the place of FL's."""
    monkeypatch.setattr(effects, "_folder", lambda name: tmp_path)

    def add(name, state, *others):
        (tmp_path / f"{name}.fst").write_bytes(preset(state, *others))

    return add


def test_every_effect_can_be_stored_as_it_comes():
    for name in effects.names():
        known = effects.table()["effects"][name]
        state = effects.state(name)
        assert len(state) in known["sizes"], name
        for knob, at in ((k, effects._position(state, k)) for k in known["knobs"]):
            assert -0.01 <= at <= 1.01, (name, knob[0], at)


def test_knobs_by_position_text_and_part_of_a_name():
    state = effects.state("fruity compressor", {"threshold": "-30 dB", "Ratio": "4:1", "atta": 0})
    now = shown("Fruity Compressor", state)
    assert now["Threshold"] == "-30.0 dB" and now["Attack"] == "0.0 ms"
    # 4:1 lies between two readings of the table. FL stores tenths.
    assert struct.unpack_from("<i", state, 8) == (40,)
    assert now["Release"] == shown("Fruity Compressor", effects.state("Fruity Compressor"))["Release"]


@pytest.mark.parametrize(
    ("name", "settings", "message"),
    [
        ("Fruity Limiterr", {}, "there is no effect 'Fruity Limiterr'; there is Fruity Limiter"),
        ("Fruity Parametric", {}, "fits several: Fruity Parametric EQ 2, Fruity Parametric EQ. Give the full name of the effect"),
        ("Fruity Limiter", {"Ceilling": "-1 dB"}, "there is no knob of Fruity Limiter 'Ceilling'; there is Limiter ceiling"),
        ("Fruity Delay 3", {"Time": "3:0"}, "never shows '3:0'; .* That is with Tempo sync off"),
        ("Fruity Delay 3", {"Time": "375 ms", "Tempo sync": "On"}, "never shows '375 ms'; .* That is with Tempo sync on"),
        ("Hyper Chorus", {"Mix": "40%"}, "40% could mean"),
        ("Fruity Filter", {"Cutoff frequency": "1 kHz"}, "shows no text to go by; give a position 0..1"),
        ("Fruity Compressor", {"Ratio": 4}, "Ratio takes a position 0..1 or a text like '-6 dB', not 4"),
        ("Fruity Compressor", {"Threshold": "9 dB"}, "Fruity Compressor: Threshold: 9 dB is out of reach"),
    ],
)
def test_mistakes(name, settings, message):
    with pytest.raises(FLError, match=message):
        effects.state(name, settings)


def test_a_switch_decides_how_a_time_is_meant():
    knob = next(k for k in effects.table()["effects"]["Fruity Delay 3"]["knobs"] if k[0] == "Time")
    for settings, synced in (({"Time": "375 ms"}, False), ({"Time": "3:0", "Tempo sync": "On"}, True)):
        place = effects._position(effects.state("Fruity Delay 3", settings), knob)
        points = effects._scale("", knob, synced).points
        around = [max(p for p in points if p[0] <= place), min(p for p in points if p[0] > place)]
        low, high = (readings(text, False)[0].number for _, text in around)
        assert low * 0.99 < (3 if synced else 375) < high * 1.01


def test_names_that_differ_in_capitals_only():
    plain = effects.state("Vintage Phaser")
    for name in ("Manual frequency", "Manual Frequency"):
        knob = next(k for k in effects.table()["effects"]["Vintage Phaser"]["knobs"] if k[0] == name)
        before = effects._position(plain, knob)
        assert effects._position(effects.state("Vintage Phaser", {name: 1 - round(before)}), knob) == 1 - round(before)


def test_presets_and_what_can_be_changed_in_them(library):
    usual = effects.state("Fruity Compressor", {"Threshold": "-20 dB"})
    library("Drums", usual, b"\x9b\1\2\3\4")
    library("Old drums", usual[:20])
    assert effects.state("Fruity Compressor", preset="drums") == usual
    changed = effects.state("Fruity Compressor", {"Attack": 0}, "Drums")
    assert shown("Fruity Compressor", changed)["Threshold"] == shown("Fruity Compressor", usual)["Threshold"]
    assert effects.state("Fruity Compressor", preset="old") == usual[:20]
    with pytest.raises(FLError, match="'Old drums' is stored in an older form"):
        effects.state("Fruity Compressor", {"Attack": 0}, "old")
    with pytest.raises(FLError, match="no preset of Fruity Compressor 'Vocals'; there is Drums, Old drums"):
        effects.state("Fruity Compressor", preset="Vocals")
    with pytest.raises(FLError, match="older form without a sidechain; give settings instead"):
        effects.with_sidechain("Fruity Compressor", effects.state("Fruity Compressor", preset="old"), 1)


def test_effects_are_described_without_fl(monkeypatch, tmp_path):
    monkeypatch.setenv("FL_STUDIO_APP", str(tmp_path / "none.app"))
    told = effects.describe("Fruity Balance")
    assert told["presets"] == [] and len(told["knobs"]) == 2


def test_what_claude_is_told_about_an_effect(library):
    library("Drums", b"")
    told = effects.describe("fruity limiter", "ceiling")
    assert told["effect"] == "Fruity Limiter" and told["presets"] == ["Drums"]
    assert told["knobs"] == [{"name": "Limiter ceiling", "default": "0.0dB", "shows": ["-InfdB", "..", "12.0dB"]}]
    kinds = effects.describe("Fruity Compressor", "type")["knobs"][0]
    assert kinds["default"] == "Hard" and len(kinds["shows"]) == 8
    silent = effects.describe("Fruity Filter", "cutoff")["knobs"][0]
    assert silent == {"name": "Cutoff frequency", "default": 1, "shows": "nothing; set it by position 0..1"}
