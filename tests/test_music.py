"""Recordings made here, so that tempo, key and notes are known."""

import numpy as np
import pytest
import soundfile as sf

from ai_fl import music
from ai_fl.audio import AudioError

RATE = 44100


def hz(pitch):
    return 440 * 2 ** ((pitch - 69) / 12)


def drums(bpm, beats=32):
    """Kick on every beat, snare on 2 and 4, hats on the eighths."""
    rng, beat = np.random.default_rng(3), 60 / bpm
    signal = np.zeros(round((beats * beat + 0.5) * RATE))

    def hit(at, sound):
        begin = round(at * RATE)
        signal[begin : begin + len(sound)] += sound[: len(signal) - begin]

    t = np.arange(round(0.15 * RATE)) / RATE
    for n in range(beats):
        hit(n * beat, np.sin(2 * np.pi * 60 * t) * np.exp(-t * 25))
        if n % 2:
            hit(n * beat, 0.5 * rng.standard_normal(len(t)) * np.exp(-t * 30))
        for half in (0, 0.5):
            hit((n + half) * beat, 0.15 * rng.standard_normal(len(t)) * np.exp(-t * 120))
    return signal


def chords(*triads, seconds=1.0, detune=0.0):
    t = np.arange(round(seconds * RATE)) / RATE
    fade = np.minimum(1, np.minimum(t, seconds - t) * 50)
    return np.concatenate(
        [
            fade * sum(np.sin(2 * np.pi * hz(p + detune) * k * t) / k for p in triad for k in (1, 2, 3))
            for triad in triads
        ]
    )


def voice(notes, vibrato=0.3, detune=0.0):
    """(pitch, seconds) sung with vibrato, partials and breath; pitch None is a pause."""
    rng, parts, phase = np.random.default_rng(5), [], 0.0
    for pitch, seconds in notes:
        t = np.arange(round(seconds * RATE)) / RATE
        if pitch is None:
            parts.append(np.zeros(len(t)))
            continue
        bent = pitch + detune + vibrato * np.sin(2 * np.pi * 5.5 * t) * np.minimum(1, t * 4)
        steps = phase + np.cumsum(2 * np.pi * hz(bent) / RATE)
        phase = steps[-1]
        tone = sum(np.sin(k * steps) / k**1.5 for k in range(1, 6))
        parts.append(tone * np.minimum(1, np.minimum(t * 40, (seconds - t) * 40)))
    signal = np.concatenate(parts)
    return 0.3 * signal + 0.002 * rng.standard_normal(len(signal))


@pytest.fixture
def saved(tmp_path):
    def save(signal):
        sf.write(tmp_path / "sound.wav", signal / np.abs(signal).max() * 0.8, RATE)
        return tmp_path / "sound.wav"

    return save


@pytest.mark.parametrize("bpm", [75, 92.5, 120, 128, 140, 174])
def test_tempo(bpm):
    found = [row["bpm"] for row in music.tempo(drums(bpm), RATE)]
    assert min(abs(guess - bpm) for guess in found) < 0.15
    # With hats on the eighths 75 is as good as 150, but nothing else is.
    assert min(abs(found[0] - bpm * octave) for octave in (0.5, 1, 2)) < 0.3


def test_a_loop_is_recognized_by_its_length():
    loop = drums(130, 16)[: round(16 * 60 / 130 * RATE)]
    assert music.tempo(loop, RATE)[0] == {"bpm": 130.0, "strength": 1.0, "bars": 4}


@pytest.mark.parametrize("detune", [0, 0.3])
def test_key(detune):
    c_major = chords((60, 64, 67), (65, 69, 72), (67, 71, 74), (60, 64, 67), detune=detune)
    assert music.key(c_major, RATE)[0]["key"] == "C major"
    f_sharp_minor = chords((54, 57, 61), (59, 62, 66), (49, 53, 56), (54, 57, 61), detune=detune)
    assert music.key(f_sharp_minor, RATE)[0]["key"] == "F# minor"


def test_silence_has_neither(saved, tmp_path):
    sf.write(tmp_path / "silence.wav", np.zeros(RATE * 5), RATE)
    found = music.tempo_and_key(tmp_path / "silence.wav")
    assert found["tempo"] == found["key"] == []
    with pytest.raises(AudioError, match="no melody"):
        music.melody(tmp_path / "silence.wav")


@pytest.mark.parametrize("detune", [0, 0.35])
def test_melody_of_a_singer(saved, detune):
    sung = [(57, 0.5), (60, 0.5), (None, 0.25), (64, 0.25), (62, 1.0), (62.0, 0.5)]
    found = music.melody(saved(voice(sung, detune=detune)), bpm=120)
    assert [n["pitch"] for n in found["notes"]] == [57, 60, 64, 62, 62]
    assert [n["start"] for n in found["notes"]] == pytest.approx([0, 1, 2.5, 3, 5], abs=0.12)
    assert [n["length"] for n in found["notes"]] == pytest.approx([1, 1, 0.5, 2, 1], abs=0.2)
    assert found["detune_cents"] == pytest.approx(100 * detune, abs=6)
    assert found["unit"] == "beats"


def test_low_and_high_lines(saved):
    for low in (33, 45, 69, 76):  # up to 1319 Hz
        line = [(low + step, 0.3) for step in (0, 2, 4, 5, 7, 12)]
        found = music.melody(saved(voice(line, vibrato=0)))
        assert [n["pitch"] - low for n in found["notes"]] == [0, 2, 4, 5, 7, 12]
        assert found["unit"] == "seconds"
