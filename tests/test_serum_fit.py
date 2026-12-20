"""The search around Serum, with a small synthesizer in its place. Needs the factory presets on disk."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from ai_fl.compare import Track, hz
from ai_fl.serum import build, catalog, fit, render
from ai_fl.serum.container import PresetError
from ai_fl.serum.render import RATE, Note

pytestmark = pytest.mark.skipif(not any(catalog.preset_files()), reason="Serum 2 presets are not installed")

SOUND = {
    "osc_a": {"volume": 0.5, "detune": 0.1, "unison": 2},
    "env1": {"decay": 0.5},
    "fx": [{"effect": "reverb", "wet": 10}],
    "mods": [{"from": "env2", "to": "filter1.cutoff", "amount": 5}],
}
NOTES = [Note(57, 0.1, 0.5), Note(64, 0.8, 0.5)]


@pytest.fixture(scope="module")
def known():
    return catalog.load()


def synth(sound, notes=NOTES, seconds=1.65, low_thump=0.0):
    """Two detuned voices that decay: detune 1 is 100 cents apart, env1.decay the time to fall by 60 dB."""
    result = np.zeros((round(seconds * RATE), 2))
    for note in notes:
        t = np.arange(round(note.length * RATE)) / RATE
        fall = 10 ** (-3 * t / sound["env1"]["decay"]) * sound["osc_a"]["volume"]
        cents = sound["osc_a"]["detune"] * 50
        voices = [sum(np.sin(2 * np.pi * hz(note.pitch + c / 100) * k * t) / k for k in range(1, 9)) for c in (-cents, cents)]
        thump = low_thump * np.sin(2 * np.pi * 80 * t)
        first = round(note.start * RATE)
        result[first : first + len(t)] += np.stack(voices, axis=1) * fall[:, None] * 0.1 + thump[:, None]
    return result


@pytest.fixture
def serum(monkeypatch):
    """Serum as a function from a preset to sound, in this process."""
    monkeypatch.setattr(render, "plugin_state", build.describe)
    monkeypatch.setattr(render, "play", lambda plugin, sound, notes, seconds: synth(
        {"osc_a": {"detune": 0.0, **sound["osc_a"]}, "env1": sound["env1"]},
        [Note(n["pitch"], n["start"], n["length"]) for n in notes], seconds,
    ))
    monkeypatch.setattr(render, "run_child", lambda module, job, timeout: Path(job["result"]).write_text(
        json.dumps(fit._search(json.loads(json.dumps(job)), None))
    ))


def example(folder, sound, gain=1.0, lead=0.25, **more):
    path = folder / "example.wav"
    sf.write(path, np.concatenate([np.zeros((round(lead * RATE), 2)), synth(sound, **more) * gain]), RATE, subtype="FLOAT")
    return path


def test_finds_the_hidden_settings_and_the_gain(serum, tmp_path):
    hidden = {"osc_a": {"volume": 0.5, "detune": 0.5}, "env1": {"decay": 1.2}}
    path = example(tmp_path, hidden, gain=0.5)
    result = fit.fit(SOUND, {"osc_a.detune": [0, 1], "env1.decay": [0.1, 3]}, path, 0.25, NOTES, True, 150)
    assert result["values"]["osc_a.detune"] == pytest.approx(0.5, abs=0.05)
    assert result["values"]["env1.decay"] == pytest.approx(1.2, abs=0.12)
    assert result["gain_db"] == pytest.approx(-6, abs=0.3)
    assert result["distance"] < 0.5 < result["distance_before"] and not result["at_the_edge"]
    assert result["sound"]["env1"]["decay"] == result["values"]["env1.decay"]
    assert result["sound"]["fx"] == SOUND["fx"]


def test_says_when_a_range_is_too_small(serum, tmp_path):
    path = example(tmp_path, {"osc_a": {"volume": 0.5, "detune": 0.1}, "env1": {"decay": 2.5}})
    assert fit.fit(SOUND, {"env1.decay": [0.1, 0.8]}, path, 0.25, NOTES, True, 60)["at_the_edge"] == ["env1.decay"]


def test_another_instrument_below_can_be_left_out(serum, tmp_path):
    path = example(tmp_path, {"osc_a": {"volume": 0.5, "detune": 0.1}, "env1": {"decay": 1.2}}, low_thump=0.5)
    ranges = {"env1.decay": [0.1, 3]}
    misled = fit.fit(SOUND, ranges, path, 0.25, NOTES, True, 60)
    clear = fit.fit(SOUND, ranges, path, 0.25, NOTES, True, 60, hz=(200, 8000))
    assert clear["distance"] < 1 < misled["distance"]
    assert clear["values"]["env1.decay"] == pytest.approx(1.2, abs=0.12)


def test_knobs_reach_every_part_and_round_whole_numbers(known):
    ranges = {"osc_a.unison": [1, 8], "filter1.cutoff": [0, 1], "fx1.wet": [0, 50], "mod1.amount": [-50, 50]}
    knobs = fit.Knobs(known, SOUND, ranges)
    assert knobs.start() == pytest.approx([1 / 7, 0.5, 0.2, 0.55])
    turned = knobs.turned(knobs.values(np.array([0.5, 0.25, 1, 0])))
    assert turned["osc_a"] == {"volume": 0.5, "detune": 0.1, "unison": 4.0}
    assert turned["filter1"] == {"cutoff": 0.25}
    assert turned["fx"][0]["wet"] == 50 and turned["mods"][0]["amount"] == -50
    assert SOUND["fx"][0]["wet"] == 10 and "filter1" not in SOUND


@pytest.mark.parametrize(
    ("ranges", "message"),
    [
        ({}, "vary 1 to"),
        ({"cutoff": [0, 1]}, "name it like"),
        ({"fx2.wet": [0, 1]}, "describes 1 of these"),
        ({"oscillator.volume": [0, 1]}, "no such module"),
        ({"osc_a.loudness": [0, 1]}, "unknown parameter"),
        ({"osc_a.volume": [1, 0]}, "is empty"),
        ({"osc_a.volume": 0.5}, "low, high"),
    ],
)
def test_impossible_ranges_are_explained_before_serum_starts(monkeypatch, tmp_path, ranges, message):
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: pytest.fail("Serum was started"))
    path = example(tmp_path, SOUND)
    with pytest.raises(PresetError, match=message):
        fit.fit(SOUND, ranges, path, 0.25, NOTES, True, 10)


def test_silence_is_no_example(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: pytest.fail("Serum was started"))
    path = example(tmp_path, SOUND, gain=0)
    with pytest.raises(PresetError, match="silent"):
        fit.fit(SOUND, {"osc_a.volume": [0, 1]}, path, 0.25, NOTES, True, 10)


def test_distance_ignores_level_but_not_width(tmp_path):
    notes = [vars(note) | {"tonal": True} for note in NOTES]
    sound = {"osc_a": {"volume": 0.5, "detune": 0.3}, "env1": {"decay": 1.0}}
    wide = synth(sound)
    heard = fit.Example(Track(wide, RATE, fit.SECONDS), notes, 20, 20000)
    same, gain = heard.distance(Track(wide / 4, RATE, fit.SECONDS))
    assert same < 0.05 and gain == pytest.approx(12.04, abs=0.05)
    mono = np.repeat(wide.mean(axis=1), 2).reshape(-1, 2)
    assert heard.distance(Track(mono, RATE, fit.SECONDS))[0] > 5
