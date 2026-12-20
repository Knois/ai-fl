"""Checks what is handed to Serum, without starting it."""

import json
import re
import subprocess

import cbor2
import pytest
import soundfile as sf

from ai_fl.serum import container, render
from ai_fl.serum.container import Preset, PresetError
from ai_fl.serum.render import JUCE_ALPHABET, Note


def preset():
    tree = {
        "product": "Serum2", "productVersion": "2.0.23", "url": "u", "vendor": "v", "version": 9.0,
        "fileType": "SerumPreset", "presetName": "Test", "presetAuthor": "A", "presetDescription": "",
        "tags": ["Bass"], "SerumGUI": {"tab": 1}, "mpeEnabled": True,
        "Oscillator0": {"plainParams": "default", "WTOsc0": {"plainParams": {"kParamTablePos": 3.0}}},
        "Macro0": {"name": "GRIT", "plainParams": {"kParamValue": 20.0}},
        "FXRack0": {"displayName": "Main", "FX": [{"type": 0, "FXDistortion": {"plainParams": "default"}}]},
        "Arp0": {}, "ArpBank": {"name": "kept"},
    }
    return Preset({"fileType": "SerumPreset"}, tree)


def juce_decode(text):
    size, _, body = text.partition(".")
    alphabet = JUCE_ALPHABET.tobytes().decode()
    number = sum(alphabet.index(char) << (6 * place) for place, char in enumerate(body))
    return (number & ((1 << 8 * int(size)) - 1)).to_bytes(int(size), "little")


@pytest.mark.parametrize("size", [0, 1, 2, 3, 4, 100])
def test_base64_of_juce(size):
    data = bytes(i * 37 % 256 for i in range(size))
    assert juce_decode(render._juce_base64(data)) == data


def test_base64_is_seamless_across_blocks():
    data = bytes(range(256)) * ((3 << 20) // 256 + 1)
    tail = render._juce_base64(data).partition(".")[2][4 << 20 :]
    assert tail == render._juce_base64(data[3 << 20 :]).partition(".")[2]


def test_state_holds_the_sound_but_not_the_file(tmp_path):
    original = preset()
    state = render.plugin_state(original)
    assert state[:4] == b"VC2!" and state[-1] == 0
    assert int.from_bytes(state[4:8], "little") == len(state) - 9
    inner = juce_decode(re.search(rb"<IComponent>(.*)</IComponent>", state).group(1).decode())
    header, cbor = container._split(inner)
    tree = cbor2.loads(cbor)
    assert header["component"] == tree["component"] == "processor"
    assert header["version"] == tree["version"] == 9.0
    assert not tree.keys() & {"fileType", "presetName", "SerumGUI", "mpeEnabled"}
    assert tree["Oscillator0"] == {"plainParams": {}, "WTOsc0": {"plainParams": {"kParamTablePos": 3.0}}}
    assert tree["Macro0"] == {"plainParams": {"kParamValue": 20.0}}
    assert tree["FXRack0"] == {"FX": [{"type": 0, "FXDistortion": {"plainParams": {}}}]}
    assert tree["Arp0"] == {"activeClip": 0} and tree["ArpBank"] == {"name": "kept"}
    assert original == preset()


def test_values_that_crash_the_host_are_refused():
    broken = preset()
    broken.tree["Oscillator0"]["plainParams"] = {"kParamEnable": True}
    with pytest.raises(PresetError, match="must be a float"):
        render.plugin_state(broken)


@pytest.fixture
def child(monkeypatch, tmp_path):
    """Replaces the process that would load Serum."""
    jobs = []
    (tmp_path / "Serum2.vst3").mkdir()
    monkeypatch.setattr(render, "PLUGIN", tmp_path / "Serum2.vst3")

    def run(command, input, **_):
        jobs.append(json.loads(input))
        sf.write(jobs[-1]["output"], [[0.0, 0.0]], 44100)
        return subprocess.CompletedProcess(command, jobs[0].get("code", 0), "", "Traceback\nValueError: no such thing")

    monkeypatch.setattr(subprocess, "run", run)
    return jobs


def test_every_variant_plays_the_same_notes(child, tmp_path):
    files = render.render_all([("a/b", preset()), ("a/b", preset())], [Note(60), Note(48, 1, 3)], 0.5, tmp_path / "out")
    assert len(set(files)) == 2 and all(f.is_file() and f.name.startswith("a-b ") for f in files)
    assert child[0]["notes"] == child[1]["notes"] and child[0]["seconds"] == 4.5


def test_a_crash_is_an_error_not_a_result(monkeypatch, child, tmp_path):
    for code, message in ((-11, "crashed"), (1, "no such thing")):
        failed = subprocess.CompletedProcess([], code, "", "Traceback\nValueError: no such thing")
        monkeypatch.setattr(subprocess, "run", lambda *_, failed=failed, **__: failed)
        with pytest.raises(PresetError, match=message):
            render.render_all([("x", preset())], [Note(60)], 0, tmp_path)


def test_impossible_notes(child, tmp_path):
    for note in (Note(60, -1), Note(60, 0, 0), Note(60, 0, 1, 2), Note(60, 0, 100)):
        with pytest.raises(PresetError):
            render.render_all([("x", preset())], [note], 0, tmp_path)
    assert child == []
