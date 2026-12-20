"""The search around Serum, with a small synthesizer in its place. Needs the factory presets on disk."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from ai_fl import server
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
        ({"oscillator.volume": [0, 1]}, "modules are osc_a"),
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


TONE = {"osc_a": {"volume": 0.5, "detune": 0.3}, "env1": {"decay": 1.0}}


def heard(samples, tonal=True, low=20, high=20000):
    return fit.Example(Track(samples, RATE, fit.SECONDS), [vars(n) | {"tonal": tonal} for n in NOTES], low, high)


def played(samples):
    return Track(samples, RATE, fit.SECONDS)


def mono(samples):
    return np.repeat(samples.mean(axis=1), 2).reshape(-1, 2)


def test_distance_ignores_level_but_not_width():
    wide = synth(TONE)
    same, gain = heard(wide).distance(played(wide / 4))
    assert same < 0.05 and gain == pytest.approx(12.04, abs=0.1)
    for example, variant in ((wide, mono(wide)), (mono(wide), wide)):
        distance, gain = heard(example).distance(played(variant))
        assert distance > 2 and abs(gain) < 4


def test_a_mono_variant_of_a_stereo_example_is_judged_by_its_tone():
    example = synth(TONE) + np.random.default_rng(0).standard_normal((round(1.65 * RATE), 2)) * 0.01
    right, gain = heard(example).distance(played(mono(synth(TONE))))
    dull = mono(synth({**TONE, "env1": {"decay": 0.15}}))
    assert abs(gain) < 3
    assert right < heard(example).distance(played(dull))[0] < heard(example).distance(played(dull * 1e-6))[0]


def test_width_a_mono_example_lacks_is_an_error():
    example = mono(synth(TONE))
    noise = np.random.default_rng(0).standard_normal(len(example)) * 0.05
    wider = example + np.stack([noise, -noise], axis=1)
    assert heard(example).distance(played(example))[0] < 0.05
    assert heard(example).distance(played(wider))[0] > 3


def test_frequencies_left_out_change_nothing():
    """Not the bands, not the gain and not the tuning."""
    example, t = synth(TONE), np.arange(round(1.65 * RATE)) / RATE
    other = 0.2 * np.sin(2 * np.pi * hz(57.35) * t)[:, None]
    distance, gain = heard(example + other, low=300).distance(played(example / 4))
    assert distance < 0.3 and gain == pytest.approx(12.04, abs=0.2)
    # Above all partials, where only the breath of the sound is left.
    breath = synth(TONE) + np.random.default_rng(0).standard_normal((len(t), 1)) * 0.01
    distance, gain = heard(breath, low=4000).distance(played(breath / 4))
    assert distance < 0.3 and gain == pytest.approx(12.04, abs=0.2)


def refused(monkeypatch, message, *arguments, **more):
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: pytest.fail("Serum was started"))
    with pytest.raises(PresetError, match=message):
        fit.fit(*arguments, **more)


@pytest.mark.parametrize(
    ("ranges", "message"),
    [
        ({"filter1.cutoff": [0.3, 1.2]}, "outside 0..1"),
        ({"osc_a.unison": [0, 8]}, "outside"),
        ({"lfo1.rate": [1, 2]}, "lfo1.rate_hz"),
    ],
)
def test_ranges_are_tried_at_both_ends_before_serum_starts(monkeypatch, tmp_path, ranges, message):
    refused(monkeypatch, message, SOUND, ranges, example(tmp_path, SOUND), 0.25, NOTES, True, 10)


@pytest.mark.parametrize(
    ("sound", "message"),
    [
        ({"filter1": None}, "filter1 must be an object"),
        ({"fx": {"effect": "reverb"}}, "fx1 must be an object"),
        ({"fx": ["reverb"]}, "fx1 must be an object"),
        ([SOUND], "sound must be an object"),
    ],
)
def test_a_malformed_sound_is_named(monkeypatch, tmp_path, sound, message):
    refused(monkeypatch, message, sound, {"filter1.cutoff": [0, 1]}, example(tmp_path, SOUND), 0.25, NOTES, True, 10)
    refused(monkeypatch, message, sound, {"fx1.wet": [0, 1]}, example(tmp_path, SOUND), 0.25, NOTES, True, 10)


@pytest.mark.parametrize(
    "note", [{"start": 0}, {"pitch": 57, "lenght": 1}, {"pitch": 57, "velocity": "loud"}, {"pitch": "H5"}, {"pitch": 57, "start": None}]
)
def test_the_tools_blame_a_note_only_for_its_own_mistakes(tmp_path, note):
    path, ranges = str(example(tmp_path, SOUND)), {"osc_a.volume": (0, 1)}
    with pytest.raises(ToolError, match="note"):
        server.serum_fit(SOUND, ranges, path, [note])
    with pytest.raises(ToolError, match="note"):
        server.serum_render([{"sound": SOUND}], [note])
    with pytest.raises(ToolError, match="^filter1 must be an object"):
        server.serum_fit({"filter1": None}, {"filter1.cutoff": (0, 1)}, path, [{"pitch": 57}])
    with pytest.raises(ToolError, match="^sound must be an object"):
        server.serum_render([{"sound": [1]}], [{"pitch": 57}])


def test_notes_that_cannot_be_played_or_heard_are_refused(monkeypatch, tmp_path):
    path, ranges = example(tmp_path, SOUND), {"osc_a.volume": [0, 1]}
    refused(monkeypatch, "velocity", SOUND, ranges, path, 0.25, [Note(57, 0, 0.5, 100)], True, 10)
    refused(monkeypatch, "ends before", SOUND, ranges, path, 0.25, [Note(57, 0.1, 0.5), Note(57, 1.5, 0.5)], True, 10)


def test_knobs_know_a_parameter_by_all_its_names(known):
    sound = {"filter1": {"cutoff": 0.2}, "lfo1": {"rate_hz": 2.0}}
    knobs = fit.Knobs(known, sound, {"filter1.freq": [0, 1], "lfo1.rate_hz": [0, 8]})
    assert knobs.start() == pytest.approx([0.2, 0.25])
    assert knobs.turned(knobs.values(np.array([0.5, 0.5]))) == {"filter1": {"cutoff": 0.5}, "lfo1": {"rate_hz": 4.0}}


def test_a_base_preset_gives_the_start(known):
    base = build.build(known, {"filter1": {"cutoff": 0.3, "resonance": 40}})
    knobs = fit.Knobs(known, {"filter1": {"cutoff": 0.6}}, {"filter1.cutoff": [0, 1], "filter1.resonance": [0, 100]}, base)
    assert knobs.start() == pytest.approx([0.6, 0.4])


def test_the_search_starts_where_a_preset_stands_though_it_does_not_say(known):
    """Presets leave defaults out, and show an LFO's speed as its rate."""
    ranges = {"lfo1.rate_hz": [0, 10], "osc_a.fine": [0, 60], "osc_a.pan": [-50, 50], "filter2.resonance": [0, 80]}
    base = build.build(known, {"osc_a": {"volume": 0.5}, "lfo1": {"rate_hz": 2.0}})
    stand = pytest.approx([0.2, 0, 0.5, 0.5], abs=1e-6)
    assert fit.Knobs(known, {}, ranges, base).start() == stand
    assert fit.Knobs(known, build.describe(base), ranges).start() == stand
    synced = build.build(known, {"lfo1": {"sync": "1/8"}})
    assert fit.Knobs(known, {}, {"lfo1.rate_hz": [0, 100]}, synced).start() == [0.5]


def test_a_search_from_a_base_that_fits_already(serum, known, tmp_path):
    hidden = {"osc_a": {"volume": 0.5, "detune": 0.5}, "env1": {"decay": 1.2}}
    preset = build.build(known, hidden)
    build.rename(preset, "Base", "", ["Wavetable"])
    base = build.save(preset, folder=tmp_path)
    path = example(tmp_path, hidden)
    result = fit.fit({}, {"osc_a.detune": [0, 1], "env1.decay": [0.1, 3]}, path, 0.25, NOTES, True, 20, base)
    assert result["distance_before"] < 0.1 and result["distance"] <= result["distance_before"]


def test_what_remains_is_told_within_the_frequencies_and_at_the_right_level(serum, tmp_path):
    """The example has a hiss that our sound lacks, and in one case another instrument below."""
    hiss = np.random.default_rng(3).standard_normal((round(1.9 * RATE), 2))
    spectrum = np.fft.rfft(hiss, axis=0)
    spectrum[np.fft.rfftfreq(len(hiss), 1 / RATE) < 8000] = 0
    hiss = np.fft.irfft(spectrum, len(hiss), axis=0) * 0.01
    remaining = []
    for thump in (0.0, 0.8):
        path = example(tmp_path, {**SOUND, "env1": {"decay": 0.5}}, gain=0.5, low_thump=thump)
        sf.write(path, sf.read(path)[0] + hiss, RATE, subtype="FLOAT")
        result = fit.fit(SOUND, {"osc_a.volume": [0.4, 0.6]}, path, 0.25, NOTES, True, 20, hz=(200, 16000))
        assert result["gain_db"] == pytest.approx(-6, abs=1.5)
        remaining.append([window["mid"] for window in result["remaining"]["after_onset"]["windows"]])
    for alone, thumping in zip(*remaining):
        assert alone[:2] == thumping[:2] == [None, None]
        assert max(map(abs, alone[2:5])) < 1 and alone[7] < -8
        assert thumping[2:5] == pytest.approx(alone[2:5], abs=1) and thumping[7] == pytest.approx(alone[7], abs=1)


def test_wishes_that_cannot_be_searched_for(monkeypatch, tmp_path):
    path = example(tmp_path, SOUND)
    for name in ("fx.wet", "mods.amount", "osc_z.volume"):
        refused(monkeypatch, "cannot vary", SOUND, {name: [0, 1]}, path, 0.25, NOTES, True, 10)
    ranges = {"osc_a.volume": [0, 1]}
    refused(monkeypatch, "tonal", SOUND, ranges, path, 0.25, [Note(57, 0.1, 0.015)], True, 10)
    t = np.arange(2 * RATE) / RATE
    sf.write(tmp_path / "low.wav", np.sin(2 * np.pi * 60 * t) * np.hanning(len(t)), RATE, subtype="FLOAT")
    low, note = tmp_path / "low.wav", [Note(57, 0.1, 0.5)]
    refused(monkeypatch, "between 4000 and 16000 Hz", SOUND, ranges, low, 0, note, False, 10, None, (4000, 16000))


def test_files_of_different_rates_have_different_partials(known):
    """At 11 kHz the fifth partial is missing that a file of 44 kHz has."""
    note = [{"pitch": 93, "start": 0.1, "length": 0.5, "tonal": True}]
    slow, fast = (Track(synth(SOUND, [Note(93, 0.1, 0.5)])[:: RATE // r], r, fit.SECONDS) for r in (11025, RATE))
    assert np.isfinite(fit.Example(slow, note, 6000, 16000).distance(fast)[0])


def test_whole_numbers_count_as_the_edge_when_they_reach_it(known):
    knobs = fit.Knobs(known, SOUND, {"osc_a.unison": [1, 4], "filter1.cutoff": [0, 1]})
    assert knobs.at_the_edge(np.array([0.9, 0.5])) == ["osc_a.unison"]
    assert knobs.at_the_edge(np.array([0.5, 0.99])) == ["filter1.cutoff"]


def test_releases_come_before_notes_that_start_with_them():
    sent = []
    plugin = type("Plugin", (), {"__call__": lambda self, messages, **_: sent.extend(messages) or np.zeros((2, 10))})()
    notes = [{"pitch": 57, "start": round(i * 0.28, 3), "length": 0.28, "velocity": 0.8} for i in range(15)]
    render.play(plugin, b"", notes, 5)
    assert [message[0] for message, _ in sent] == [0x90] + [0x80, 0x90] * 14 + [0x80]


@pytest.mark.parametrize(("step", "digits"), [(0.075, 9), (60 / 110 / 2, 3), (60 / 107 / 4, 2)])
def test_a_repeated_note_is_never_released_by_the_one_before(step, digits):
    """Whatever the rounding of the times: pedalboard cuts them off to whole samples, as 32-bit floats."""
    sent = []
    plugin = type("Plugin", (), {"__call__": lambda self, messages, **_: sent.extend(messages) or np.zeros((2, 10))})()
    starts = [round(i * step, digits) for i in range(120)]
    notes = [{"pitch": pitch, "start": s, "length": round(step, digits), "velocity": 0.8} for s in starts for pitch in (57, 64)]
    render.play(plugin, b"", [*notes, notes[0]], 60)
    for pitch in (57, 64):
        own = [(int(np.float32(time) * np.float32(RATE)), m[0]) for m, time in sent if m[1] == pitch]
        assert [kind for _, kind in own] == [0x90, 0x80] * 120
        assert all(a[0] < b[0] for a, b in zip(own, own[1:]))


def test_notes_that_overlap_keep_their_length():
    sent = []
    plugin = type("Plugin", (), {"__call__": lambda self, messages, **_: sent.extend(messages) or np.zeros((2, 10))})()
    render.play(plugin, b"", [vars(Note(57, 0, 2)), vars(Note(60, 1, 2))], 4)
    assert [(m[0], m[1], time) for m, time in sent] == [(0x90, 57, 0), (0x90, 60, 1), (0x80, 57, 2), (0x80, 60, 3)]
