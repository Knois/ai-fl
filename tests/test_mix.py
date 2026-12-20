"""A mix of four known parts, run through a known clipper."""

import math
import weakref
from functools import partial

import numpy as np
import pytest
import soundfile as sf

from ai_fl import mix, server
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


def balance(original, parts, tries=250):
    return mix.balance(original, {name: lambda track=track: track for name, track in parts.items()}, tries)


def test_soft_clip_is_linear_below_the_threshold_and_never_passes_full_scale():
    ramp = np.linspace(-3, 3, 601)
    clipped = mix.soft_clip(ramp, 0.5)
    quiet = np.abs(ramp) <= 0.5
    assert clipped[quiet] == pytest.approx(ramp[quiet])
    assert (np.diff(clipped) > 0).all() and np.abs(clipped).max() < 1
    # Measured on the plugin: the curve leaves the threshold without a corner.
    assert mix.soft_clip(np.array([1.0]), 0.5)[0] == pytest.approx(0.5 + 0.5 * (1 - np.exp(-1)))
    assert mix.soft_clip(ramp, 1.0) is ramp


# Measured in FL: the position of a volume knob of 160 steps, and what it does to the level.
MEASURED = {
    20: -26.85, 40: -19.05, 55: -14.88, 70: -11.34, 85: -8.14, 100: -5.18, 115: -2.36, 128: 0.0, 144: 2.83, 160: 5.59,
}


@pytest.mark.parametrize(("place", "db"), MEASURED.items())
def test_volume_knobs_follow_what_was_measured(place, db):
    assert mix.knob_db(place / 128) == pytest.approx(db, abs=0.02)
    assert mix.knob(mix.knob_db(place / 128)) == pytest.approx(place / 128)


def test_volume_knobs_end():
    assert mix.knob(20) == 1.25 and mix.knob(-math.inf) == 0 and mix.knob_db(0) == -math.inf


def test_clipper_settings_in_the_plugins_numbers():
    assert mix.clipper_settings(1, 0) == (128, 128)
    # Measured in FL: 100 gives -5.18 dB.
    assert mix.clipper_settings(0.6, -5.18) == (77, 100)
    assert mix.clipper_settings(0.6, 5.59) == (77, 160)


def test_finds_the_levels_and_the_clipper_of_a_recording():
    result = balance(recording(lead_in=0.3), PARTS, tries=220)
    found = {name: change - result["change_db"]["bass"] for name, change in result["change_db"].items()}
    assert found == pytest.approx({name: gain - GAINS["bass"] for name, gain in GAINS.items()}, abs=1.2)
    assert result["master"]["threshold"] == pytest.approx(0.5, abs=0.12)
    assert result["error_db"] < 0.5 < result["error_before_db"]
    # What goes in and what comes out belong together: the mix has to have the original's level.
    drive = result["change_db"]["bass"] - GAINS["bass"] - 20 * np.log10(4)
    assert result["master"]["output_db"] + drive == pytest.approx(-4, abs=1.2)


def test_names_the_part_that_stands_out():
    gains = {**GAINS, "bass": 0.0, "chords": 0.0, "lead": 0.0, "bells": 12.0}
    assert balance(recording(gains=gains), PARTS, tries=40)["stands_out"] == ["bells"]


def test_parts_nobody_hears_move_with_the_others_and_are_named():
    quiet = {name: Track(PARTS[copy].samples * 1e-3, RATE, GRID) for name, copy in (("hum", "bells"), ("hiss", "lead"))}
    result = balance(recording(), PARTS | quiet, tries=80)
    changes = result["change_db"]
    assert result["hardly_heard"] == ["hum", "hiss"]
    assert changes["hum"] == changes["hiss"] == pytest.approx(np.median([changes[name] for name in PARTS]), abs=0.06)


@pytest.mark.parametrize("left", [0, 0.01])
def test_bars_we_have_not_rebuilt_yet_are_left_out_and_named(left):
    """An intro or effect that only the original has must not pull the levels of everything else."""
    parts = {}
    for name, track in PARTS.items():
        samples = track.samples.copy()
        for bar in (5, 6):
            samples[(bar - 1) * 2 * RATE : bar * 2 * RATE] *= left
        parts[name] = Track(samples, RATE, GRID)
    result = balance(recording(), parts, tries=220)
    found = {name: change - result["change_db"]["bass"] for name, change in result["change_db"].items()}
    assert found == pytest.approx({name: gain - GAINS["bass"] for name, gain in GAINS.items()}, abs=1.2)
    assert result["bars_without_parts"] == [5, 6] and result["error_db"] < 0.5


@pytest.mark.parametrize("beat", [0, 1, 2, 3])
def test_a_part_is_heard_wherever_in_the_bar_it_plays(beat):
    t = np.arange(RATE // 3) / RATE
    hit = (np.sin(2 * np.pi * 400 * t) * np.exp(-12 * t) * 0.1)[:, None].repeat(2, axis=1)
    grid, beat_length = Grid(75), round(0.8 * RATE)
    drum, bed = np.zeros((SECONDS * RATE, 2)), PARTS["bass"].samples
    for start in range(beat * beat_length, len(drum) - len(hit), 4 * beat_length):
        drum[start : start + len(hit)] = hit
    original = Track(bed + drum * 10**0.5, RATE, grid)
    result = balance(original, {"bed": Track(bed, RATE, grid), "drum": Track(drum, RATE, grid)}, tries=120)
    assert result["change_db"]["drum"] - result["change_db"]["bed"] == pytest.approx(10, abs=1)
    assert "drum" not in result["hardly_heard"]


def test_one_part_alone_is_heard():
    assert balance(recording(gains={**GAINS, "bass": -90}), {"lead": PARTS["lead"]}, tries=20)["hardly_heard"] == []


def test_one_part_beside_one_nobody_hears():
    hiss = Track(PARTS["bells"].samples * 1e-3, RATE, GRID)
    original = Track(PARTS["lead"].samples * 0.5, RATE, GRID)
    assert balance(original, {"lead": PARTS["lead"], "hiss": hiss}, tries=20)["hardly_heard"] == ["hiss"]


def with_bars(track, bars, gain):
    """The track with other levels in these bars of 2 seconds."""
    samples = track.samples.copy()
    for bar in bars:
        samples[(bar - 1) * 2 * RATE : bar * 2 * RATE] *= gain
    return Track(samples, RATE, GRID)


def test_a_part_that_plays_alone_and_far_too_quiet_is_still_balanced():
    """Its bars are not ones that have not been rebuilt: the tone is the original's."""
    intro = range(1, 5)
    others = {name: with_bars(PARTS[name], intro, 0) for name in ("bass", "lead", "bells")}
    keys = with_bars(part([60, 64, 67], 5), range(5, 13), 0)
    total = sum(track.samples for track in others.values()) + keys.samples * 10 ** (18 / 20)
    result = balance(Track(total, RATE, GRID), {**others, "keys": keys}, tries=150)
    assert result["bars_without_parts"] == [] and "keys" not in result["hardly_heard"]
    assert result["change_db"]["keys"] - result["change_db"]["bass"] == pytest.approx(18, abs=2)
    assert result["stands_out"] == ["keys"]


def test_an_excerpt_that_ends_within_a_bar():
    original = recording()
    result = balance(Track(original.samples[: round(4.54 * 2 * RATE)], RATE, GRID), PARTS, tries=150)
    assert result["error_db"] < 0.6


def test_the_output_stays_within_the_knob():
    original = Track(PARTS["bass"].samples * 4, RATE, GRID)
    loud = {"bass": PARTS["bass"]}
    result = balance(original, loud, tries=20)
    assert result["master"]["output_db"] <= 5.6


def test_parts_and_recording_that_do_not_meet():
    late = Track(np.concatenate([np.zeros((16 * RATE, 2)), recording().samples]), RATE, GRID)
    short = {"lead": Track(PARTS["lead"].samples[: 16 * RATE], RATE, GRID)}
    with pytest.raises(AudioError, match="original is silent where the parts play"):
        balance(late, short)
    with pytest.raises(AudioError, match="check first_beat"):
        balance(Track(recording().samples, RATE, Grid(120, 24)), PARTS)
    ends_early = Track(recording().samples[: 8 * RATE], RATE, GRID)
    with pytest.raises(AudioError, match="lead is silent in the 4 bars of the original"):
        balance(ends_early, {"bass": PARTS["bass"], "lead": with_bars(PARTS["lead"], range(1, 6), 0)})


def test_the_tool_opens_the_files_itself(tmp_path):
    files = {}
    for name, track in {"original": recording(lead_in=0.5), "bass": PARTS["bass"], "chords": PARTS["chords"]}.items():
        files[name] = str(tmp_path / f"{name}.wav")
        sf.write(files[name], track.samples, RATE, subtype="FLOAT")
    result = server.audio_balance(files.pop("original"), files, 120, 0.5)
    assert set(result["change_db"]) == {"bass", "chords"} and set(result["master"]) == {"threshold", "output_db"}


def test_impossible_requests():
    with pytest.raises(AudioError, match="parts"):
        balance(recording(), {})
    silent = Track(np.zeros((RATE * SECONDS, 2)), RATE, GRID)
    with pytest.raises(AudioError, match="original is silent"):
        balance(silent, PARTS)
    with pytest.raises(AudioError, match="pads is silent"):
        balance(recording(), PARTS | {"pads": silent})
    with pytest.raises(AudioError, match="one sample rate"):
        balance(recording(), PARTS | {"pads": Track(PARTS["lead"].samples[::2], RATE // 2, GRID)})


def test_no_more_than_one_stem_is_held_open():
    """A dozen stems of a whole song do not fit into memory."""
    held, most = [], 0

    def opened(track):
        nonlocal most
        copy = Track(track.samples.copy(), RATE, GRID)
        held.append(weakref.ref(copy.samples))
        most = max(most, sum(ref() is not None for ref in held))
        return copy

    mix.balance(recording(), {name: partial(opened, track) for name, track in PARTS.items()}, 10)
    assert len(held) >= 2 * len(PARTS) and most <= 2
