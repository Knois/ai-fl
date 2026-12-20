"""A mix of four known parts, run through a known clipper."""

import numpy as np
import pytest

from ai_fl import mix
from ai_fl.audio import AudioError
from ai_fl.compare import Grid, Track, hz

RATE = 22050
GRID = Grid(120)
SECONDS = 24


def part(pitches, seed, width=0.0):
    """One chord a bar for each pitch, with a little of its own noise."""
    rng, t = np.random.default_rng(seed), np.arange(2 * RATE) / RATE
    bars = []
    for bar in range(SECONDS // 2):
        pitch = pitches[bar % len(pitches)]
        signal = np.zeros((len(t), 2))
        if pitch is not None:
            wave = sum(np.sin(2 * np.pi * hz(pitch) * k * t) / k for k in range(1, 5)) * np.exp(-t)
            noise = rng.standard_normal((len(t), 2)) * 0.01
            signal = np.stack([wave, wave * (1 - width)], axis=1) * 0.1 + noise * 0.1
        bars.append(signal)
    return Track(np.concatenate(bars), RATE, GRID)


PARTS = {
    "bass": part([29, 33, 26], 1),
    "chords": part([60, None, 62, 65], 2, width=0.6),
    "lead": part([None, None, 77, 81, 79], 3),
    "bells": part([96, 93], 4, width=1.0),
}
GAINS = {"bass": 9.0, "chords": -4.0, "lead": 3.0, "bells": -8.0}


def recording(threshold=0.5, post=-4.0, gains=GAINS, lead_in=0.0):
    total = sum(track.samples * 10 ** (gains[name] / 20) for name, track in PARTS.items())
    samples = mix.soft_clip(total * 4, threshold) * 10 ** (post / 20)
    return Track(np.concatenate([np.zeros((round(lead_in * RATE), 2)), samples]), RATE, Grid(120, lead_in))


def test_soft_clip_is_linear_below_the_threshold_and_never_passes_full_scale():
    ramp = np.linspace(-3, 3, 601)
    clipped = mix.soft_clip(ramp, 0.5)
    quiet = np.abs(ramp) <= 0.5
    assert clipped[quiet] == pytest.approx(ramp[quiet])
    assert (np.diff(clipped) > 0).all() and np.abs(clipped).max() < 1
    # Measured on the plugin: the curve leaves the threshold without a corner.
    assert mix.soft_clip(np.array([1.0]), 0.5)[0] == pytest.approx(0.5 + 0.5 * (1 - np.exp(-1)))
    assert mix.soft_clip(ramp, 1.0) is ramp


def test_clipper_settings_in_the_plugins_numbers():
    assert mix.clipper_settings(1, 0) == (128, 128)
    # Measured in FL: 100 gives -5.18 dB.
    assert mix.clipper_settings(0.6, -5.18) == (77, 100)
    assert mix.clipper_settings(0.6, 5.59) == (77, 160)


def test_finds_the_levels_and_the_clipper_of_a_recording():
    result = mix.balance(recording(lead_in=0.3), PARTS, tries=220)
    found = {name: change - result["change_db"]["bass"] for name, change in result["change_db"].items()}
    assert found == pytest.approx({name: gain - GAINS["bass"] for name, gain in GAINS.items()}, abs=1.2)
    assert result["master"]["threshold"] == pytest.approx(0.5, abs=0.12)
    assert result["error_db"] < 0.5 < result["error_before_db"]
    # What goes in and what comes out belong together: the mix has to have the original's level.
    drive = result["change_db"]["bass"] - GAINS["bass"] - 20 * np.log10(4)
    assert result["master"]["output_db"] + drive == pytest.approx(-4, abs=1.2)


def test_names_the_part_that_stands_out():
    gains = {**GAINS, "bass": 0.0, "chords": 0.0, "lead": 0.0, "bells": 12.0}
    assert mix.balance(recording(gains=gains), PARTS, tries=40)["stands_out"] == ["bells"]


def test_parts_nobody_hears_move_with_the_others_and_are_named():
    quiet = {name: Track(PARTS[copy].samples * 1e-4, RATE, GRID) for name, copy in (("hum", "bells"), ("hiss", "lead"))}
    result = mix.balance(recording(), PARTS | quiet, tries=80)
    changes = result["change_db"]
    assert result["hardly_heard"] == ["hum", "hiss"]
    assert changes["hum"] == changes["hiss"] == pytest.approx(np.median([changes[name] for name in PARTS]), abs=0.06)


def test_impossible_requests():
    with pytest.raises(AudioError, match="parts"):
        mix.balance(recording(), {})
    silent = Track(np.zeros((RATE * SECONDS, 2)), RATE, GRID)
    with pytest.raises(AudioError, match="silent"):
        mix.balance(silent, PARTS)
