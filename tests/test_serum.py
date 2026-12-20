"""Runs against the factory presets of the installed Serum 2."""

import numpy as np
import pytest
import soundfile as sf

from ai_fl.serum import build, catalog, container
from ai_fl.serum.container import PresetError

FILES = [p for p in catalog.preset_files() if not p.is_relative_to(build.USER_DIR)]
pytestmark = pytest.mark.skipif(not FILES, reason="Serum 2 presets are not installed")

REESE = {
    "osc_a": {"wavetable": "Basic Mini", "octave": -1, "unison": 7, "detune": 0.15},
    "osc_b": {"octave": -1, "fine": 9, "route": "filter1"},
    "sub": {"shape": "Triangle", "octave": -1, "route": "bypass"},
    "filter1": {"type": "MgL24", "cutoff": 0.4, "resonance": 15},
    "lfo1": {"rate_hz": 0.3},
    "macro1": {"name": "GROWL", "value": 25},
    "global": {"mono_toggle": True},
    "fx": [
        {"effect": "distortion", "drive": 30, "wet": 40},
        {"effect": "eq", "gain1": -3},
        {"effect": "reverb", "type": "kVintage", "wet": 12},
    ],
    "mods": [
        {"from": "lfo1", "to": "filter1.cutoff", "amount": 20, "bipolar": True},
        {"from": "macro1", "to": "fx1.wet", "amount": 60, "via": "velocity"},
    ],
}


@pytest.fixture(scope="module")
def known():
    return catalog.load()


def test_encoder_reproduces_every_factory_preset():
    """Byte identity proves types, float widths and key order all match Serum's own."""
    different = [p.name for p in FILES if container.encode_cbor(container.read(p).tree) != container.read_cbor(p)]
    assert different == []


def test_saved_preset_reads_back(known, tmp_path):
    preset = build.build(known, REESE)
    build.rename(preset, "Тест", "déjà", ["Wavetable"])
    path = build.save(preset, folder=tmp_path)
    again = container.read(path)
    assert again.tree == preset.tree
    assert again.header["presetName"] == "Тест"
    assert [p.name for p in tmp_path.iterdir()] == ["Тест.SerumPreset"]


def test_description_survives_the_round_trip(known):
    first = build.describe(build.build(known, REESE))
    assert first["sub"]["route"] == "bypass" and first["osc_b"]["route"] == "filter1"
    assert first["fx"][2] == {"effect": "reverb", "type": "kVintage", "wet": 12.0}
    assert first["mods"][1] == {"from": "macro1", "to": "fx1.wet", "amount": 60.0, "via": "velocity"}
    for settings in first.values():
        if isinstance(settings, dict) and settings.get("beat_sync") == 0.0:
            del settings["beat_sync"]
            settings["rate_hz"] = settings.pop("rate")
    assert build.describe(build.build(known, first)) == build.describe(build.build(known, REESE))


def test_structure_matches_factory_presets(known):
    """Every module has only keys that Serum itself writes there."""
    seen: dict[str, set[str]] = {}
    for path in FILES:
        for name, node in container.read(path).tree.items():
            if isinstance(node, dict):
                seen.setdefault(name, set()).update(node)
    tree = build.build(known, REESE).tree
    assert set(tree) <= set(seen) | {k for k in container.read(FILES[0]).tree}
    for name, node in tree.items():
        if isinstance(node, dict):
            assert set(node) <= seen[name], name


def test_untouched_and_switched_off_modules(known):
    tree = build.build(known, {"osc_b": {}, "filter1": {"wet": 100, "key_track": False}}).tree
    assert tree["Oscillator0"]["plainParams"] == {"kParamEnable": 0.0}
    assert tree["Oscillator1"]["plainParams"] == {"kParamEnable": 1.0}
    assert tree["VoiceFilter0"]["plainParams"] == {"kParamEnable": 1.0}
    assert known.blank.tree["Oscillator1"]["plainParams"] == "default"


@pytest.mark.parametrize(
    ("sound", "message"),
    [
        ({"osc_a": {"wobble": 1}}, "unknown parameter"),
        ({"osc_a": {"octave": 9}}, "outside"),
        ({"osc_a": {"unison": 2.5}}, "whole numbers"),
        ({"osc_a": {"volume": float("nan")}}, "outside"),
        ({"osc_a": {"wavetable": "No Such Table"}}, "unknown wavetable"),
        ({"osc_a": {"type": "kOsc_Sample"}}, "wavetable engine"),
        ({"filter1": {"type": "Banana"}}, "no option"),
        ({"filter1": {"type": 3}}, "takes one of"),
        ({"filter3": {}}, "unknown module"),
        ({"fx": [{"effect": "toaster"}]}, "unknown effect"),
        ({"mods": [{"from": "lfo1", "to": "fx1.wet", "amount": 1}]}, "0 effects"),
        ({"mods": [{"from": "moon", "to": "filter1.cutoff", "amount": 1}]}, "unknown modulation source"),
        ({"mods": [{"from": "lfo1", "to": "filter1.type", "amount": 1}]}, "cannot modulate"),
        ({"lfo1": {"sync": "1/3"}}, "rate_hz"),
    ],
)
def test_bad_descriptions_are_refused(known, sound, message):
    with pytest.raises(PresetError, match=message):
        build.build(known, sound)


def test_crashing_value_types_never_reach_a_file(known):
    preset = build.build(known, REESE)
    for value in (True, 1):
        preset.tree["Env0"]["plainParams"] = {"kParamAttack": value}
        with pytest.raises(PresetError, match="must be a float"):
            container.dumps(preset)


def test_existing_presets_are_not_replaced_silently(known, tmp_path):
    preset = build.build(known, REESE)
    build.rename(preset, "Twice", "", [])
    before = build.save(preset, folder=tmp_path).read_bytes()
    build.rename(preset, "Twice", "changed", [])
    with pytest.raises(PresetError, match="already exists"):
        build.save(preset, folder=tmp_path)
    assert (tmp_path / "Twice.SerumPreset").read_bytes() == before
    build.save(preset, overwrite=True, folder=tmp_path)
    assert (tmp_path / "Twice.SerumPreset").read_bytes() != before
    for name in ("../escape", ".hidden", ""):
        build.rename(preset, name, "", [])
        with pytest.raises(PresetError, match="file name"):
            build.save(preset, folder=tmp_path)


def test_every_factory_preset_can_be_described_and_edited(known):
    for path in FILES:
        preset = container.read(path)
        build.describe(preset)
        if preset.header["version"] >= catalog.MIN_VERSION:
            edited = build.build(known, {"filter1": {"cutoff": 0.3}}, preset)
            container.dumps(edited)


def test_noise_sample_replaces_a_generated_noise(known):
    base = build.build(known, {"noise": {"noise_type": "White", "volume": 0.5}})
    preset = build.build(known, {"noise": {"sample": "CymMicBleed"}}, base)
    engine = preset.tree["Oscillator3"]["NoiseOsc3"]
    assert engine["relativePathToNoiseSample"] == "Organics/CymMicBleed.wav"
    assert engine["numChannels"] == 2 and engine["sampleRate"] == 44100
    described = build.describe(preset)["noise"]
    assert described["sample"] == "Organics/CymMicBleed.wav" and "noise_type" not in described
    assert build.build(known, {"noise": described}).tree["Oscillator3"] == preset.tree["Oscillator3"]
    assert "sample" not in build.describe(base)["noise"]


@pytest.mark.parametrize(
    ("sound", "message"),
    [
        ({"noise": {"sample": "nothing like this"}}, "unknown noise sample"),
        ({"noise": {"sample": "CymMicBleed", "noise_type": "Pink"}}, "not both"),
        ({"noise": {"sample": "CymMicBleed", "noiseType": "Pink"}}, "not both"),
        ({"osc_a": {"wavetable_inside": "mine, 64 frames"}}, "take that preset as the base"),
        ({"osc_a": {"wavetable_from": {"file": "x.wav"}}}, "wavetable_from takes"),
        ({"sub": {"wavetable_from": {}}}, "has no wavetable"),
        (
            {"osc_a": {"wavetable_from": {"file": "/nowhere.wav", "pitch": 60, "starts": [0], "seconds": 1}}},
            "cannot read",
        ),
    ],
)
def test_sources_that_cannot_work_are_explained(known, sound, message):
    with pytest.raises(PresetError, match=message):
        build.build(known, sound)


@pytest.fixture
def recording(tmp_path):
    """A note of A3 played twice: its second partial grows from nothing to as loud as the first."""
    t = np.arange(22050) / 44100
    note = np.sin(2 * np.pi * 220 * t) + t / t[-1] * np.sin(2 * np.pi * 440 * t)
    sf.write(tmp_path / "note.wav", np.concatenate([np.zeros(4410), note, note, np.zeros(4410)]) / 4, 44100)
    return {"file": str(tmp_path / "note.wav"), "pitch": 57, "starts": [0.1, 0.6], "seconds": 0.45}


def test_wavetable_follows_a_recorded_note(known, recording):
    preset = build.build(known, {"osc_b": {"wavetable_from": recording, "volume": 0.5}})
    engine = preset.tree["Oscillator1"]["WTOsc1"]
    assert "relativePathToWT" not in engine
    frames = np.array(engine["embeddedWTData"]).reshape(-1, 2048)
    levels = np.abs(np.fft.rfft(frames, axis=1))[:, 1:5]
    growth = levels[:, 1] / levels[:, 0]
    assert growth[[16, 32, 48]] == pytest.approx([0.23, 0.46, 0.69], abs=0.06)
    assert (levels[:, 2] < levels[:, 0] / 1000).all()
    assert np.abs(frames).max() == pytest.approx(1)


def test_wavetable_inside_a_preset_survives_an_edit(known, recording, tmp_path):
    preset = build.build(known, {"osc_a": {"wavetable_from": recording}})
    build.rename(preset, "Own", "", ["Wavetable"])
    again = container.read(build.save(preset, folder=tmp_path))
    edited = build.build(known, {"osc_a": {"volume": 0.3}}, again)
    assert edited.tree["Oscillator0"]["WTOsc0"]["embeddedWTData"] == again.tree["Oscillator0"]["WTOsc0"]["embeddedWTData"]
    assert build.describe(edited)["osc_a"]["wavetable_inside"] == "note, 64 frames"
    changed = build.build(known, {"osc_a": {"wavetable": "Basic Mini"}}, again)
    assert "embeddedWTData" not in changed.tree["Oscillator0"]["WTOsc0"]


def test_gain_goes_to_the_end_of_the_chain(known):
    preset = build.build(known, REESE)
    before = build.describe(preset)
    build.amplify(known, preset, 20)
    after = build.describe(preset)
    assert after["fx"][:3] == before["fx"] and after["mods"] == before["mods"]
    assert [unit["effect"] for unit in after["fx"][3:]] == ["utils", "utils"]
    assert sum(40 * np.log10(unit["level_out"] / 0.5) for unit in after["fx"][3:]) == pytest.approx(20, abs=0.1)
    build.amplify(known, preset, 0)
    assert build.describe(preset) == after
    for db in (float("inf"), float("nan"), 500):
        with pytest.raises(PresetError, match="dB"):
            build.amplify(known, preset, db)


def test_gain_reaches_sources_that_pass_the_effects_by(known):
    def direct(db, **more):
        preset = build.build(known, {"osc_a": {"volume": 0.4, "route": "direct"}, **more})
        build.amplify(known, preset, db)
        return preset.tree["Global0"]["plainParams"]

    # Measured in Serum.
    assert direct(5.83)["kParamDirectVol"] == pytest.approx(1.0, abs=0.001)
    assert direct(-12.19)["kParamDirectVol"] == pytest.approx(0.1, abs=0.001)
    raised = {"global": {"direct_vol": 1.0}}
    assert direct(5.92, **raised)["kParamDirectVol"] == pytest.approx(2.0, abs=0.001)
    for db, more in ((20, {}), (-30, {}), (8, raised)):
        with pytest.raises(PresetError, match="direct"):
            direct(db, **more)
    ordinary = build.build(known, {"osc_a": {"volume": 0.4}, "sub": {"route": "direct"}})
    ordinary.tree["Oscillator4"]["plainParams"] = {"kParamEnable": 0.0}
    build.amplify(known, ordinary, 20)
    assert ordinary.tree["Global0"]["plainParams"] == "default"


@pytest.mark.parametrize("name", ["KY - Harpsichord", "BA - Neon Drive"])
def test_gain_reaches_buses_and_filters_that_pass_the_effects_by(known, name):
    """Measured in Serum: without it, +6 dB made the first of them 1.4 dB louder."""
    preset = container.read(next(path for path in FILES if path.stem == name))
    chain = len(preset.tree["FXRack0"]["FX"] or [])
    build.amplify(known, preset, 5.83)
    assert preset.tree["Global0"]["plainParams"]["kParamDirectVol"] == pytest.approx(1.0, abs=0.001)
    assert [build.fx_name(unit) for unit in preset.tree["FXRack0"]["FX"][chain:]] == ["FXUtils"]


def test_every_noise_sample_of_the_library_can_be_used(known):
    """Factory presets store the length, rate and channels of the sample they use."""
    used = 0
    for path in FILES:
        engine = container.read(path).tree.get("Oscillator3", {}).get("NoiseOsc3", {})
        if "numFrames" in engine and (name := engine.get("relativePathToNoiseSample")):
            meta = catalog.noise_meta(known.noises[name.lstrip("/")])
            assert meta == {key: engine[key] for key in meta}, name
            used += 1
    assert used > 100 and {".wav", ".flac", ".aif"} <= {path.suffix for path in known.noises.values()}


def test_samples_no_preset_uses_are_offered_too(known):
    on_disk = {p for p in (catalog.ROOT / catalog.NOISES).rglob("*") if p.suffix.lower() in (".wav", ".flac", ".aif")}
    assert len(on_disk) > 100 and on_disk <= set(known.noises.values())


def test_a_sample_takes_the_place_of_the_audio_input(known):
    """Of the factory presets only a vocoder listens to the host instead."""
    vocoder = container.read(next(path for path in FILES if path.stem == "SerumFX - Vocoder"))
    assert vocoder.tree["Oscillator3"]["NoiseOsc3"]["sampleFromAudioInput"]
    preset = build.build(known, {"noise": {"sample": "Organics/AC hum1.wav"}}, vocoder)
    assert "sampleFromAudioInput" not in preset.tree["Oscillator3"]["NoiseOsc3"]


def test_silence_and_notes_too_high_make_no_wavetable(known, recording, tmp_path):
    sf.write(tmp_path / "silence.wav", np.zeros(44100), 44100)
    with pytest.raises(PresetError, match="silent"):
        build.build(known, {"osc_a": {"wavetable_from": {**recording, "file": str(tmp_path / "silence.wav"), "starts": [0.1]}}})
    sf.write(tmp_path / "low.wav", np.ones(22050) / 2, 22050)
    with pytest.raises(PresetError, match="too high"):
        build.build(known, {"osc_a": {"wavetable_from": {"file": str(tmp_path / "low.wav"), "pitch": 126, "starts": [0], "seconds": 0.1}}})
    with pytest.raises(PresetError, match="0.95 s"):
        build.build(known, {"osc_a": {"wavetable_from": {**recording, "starts": [0.1, 0.95]}}})


def test_a_wavetable_may_use_a_note_up_to_its_end(known, tmp_path):
    t = np.arange(44100) / 44100
    sf.write(tmp_path / "f1.wav", np.sin(2 * np.pi * 43.65 * t) / 2, 44100)
    wanted = {"file": str(tmp_path / "f1.wav"), "pitch": 29, "starts": [0]}
    build.build(known, {"osc_a": {"wavetable_from": {**wanted, "seconds": 0.95}}})
    with pytest.raises(PresetError, match="ends before"):
        build.build(known, {"osc_a": {"wavetable_from": {**wanted, "seconds": 0.98}}})
