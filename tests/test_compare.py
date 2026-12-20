"""Pairs of synthetic recordings that differ in one known way."""

import struct
import zlib

import numpy as np
import pytest
import soundfile as sf

from ai_fl.audio import AudioError
from ai_fl.compare import EDGES, Grid, Track, hz, picture, sections, sound

RATE = 44100
TEMPO = 120  # a bar lasts 2 s
BARS = 4


def tone(pitch, partials=(1, 0.5, 0.35, 0.25), cents=0.0, seconds=BARS * 2.0, rate=RATE):
    t = np.arange(round(seconds * rate)) / rate
    base = hz(pitch + cents / 100)
    return sum(a * np.sin(2 * np.pi * base * (n + 1) * t) for n, a in enumerate(partials)) * 0.2


def hits(click=1.0, width=1.0, tail=30.0):
    """Noise bursts on every beat: a click of 5 ms and a tail whose channels differ by `width`."""
    rng, signal = np.random.default_rng(4), np.zeros((BARS * 2 * RATE, 2))
    t = np.arange(RATE // 2) / RATE
    for beat in range(BARS * 4):
        shared, own = rng.standard_normal((2, len(t)))
        burst = np.stack([shared + width * own, shared - width * own], axis=1) * 0.05
        burst *= (np.exp(-t * tail) + click * 3 * (t < 0.005))[:, None]
        signal[beat * RATE // 2 :][: len(t)] += burst
    return signal


@pytest.fixture
def track(tmp_path):
    def make(samples, first_beat=0.0, rate=RATE):
        path = tmp_path / f"{len(list(tmp_path.iterdir()))}.wav"
        lead = np.zeros((round(first_beat * rate), *samples.shape[1:]))
        sf.write(path, np.concatenate([lead, samples]), rate, subtype="FLOAT")
        return Track.load(path, Grid(TEMPO, first_beat))

    return make


def test_a_recording_equals_itself_whatever_its_start_and_rate(track):
    original = track(tone(57), first_beat=0.37)
    ours = track(tone(57, rate=48000), rate=48000)
    result = sections(original, ours, [(1, 3), (3, 5)])
    assert result["mean_error_db"] < 0.1
    assert [row["level"] for row in result["sections"]] == pytest.approx([0, 0], abs=0.1)
    assert all(not row["too_quiet"] and not row["too_loud"] for row in result["sections"])


def test_bands_and_notes_name_what_changed(track):
    result = sections(track(tone(45) + tone(72)), track(tone(45) + tone(72) / 2), [(1, 5)])["sections"][0]
    place = next(i for i, edge in enumerate(EDGES) if edge > 72) - 1
    assert result["mid"][place] == pytest.approx(-6, abs=0.3)
    assert result["mid"][1] is None or abs(result["mid"][1]) < 0.3
    assert {"note": "C6", "change": -6} in [{k: n[k] for k in ("note", "change")} for n in result["too_quiet"]]
    assert result["too_loud"] == []


def test_mono_against_wide_shows_in_the_side_alone(track):
    wide = np.stack([tone(57), tone(57, (1, -0.5, 0.35, -0.25))], axis=1)
    mono = np.repeat(wide.mean(axis=1), 2).reshape(-1, 2)
    row = sections(track(wide), track(mono), [(1, 5)])["sections"][0]
    assert max(abs(v) for v in row["mid"] if v is not None) < 0.1
    assert min(v for v in row["side"] if v is not None) < -40


def test_crest_reveals_a_clipper(track):
    signal = tone(45) * (1 + np.sin(2 * np.pi * np.arange(BARS * 2 * RATE) / RATE))
    crests = sections(track(np.clip(signal, -0.15, 0.15)), track(signal), [(1, 5)])["sections"][0]["crest_db"]
    assert crests["ours"] - crests["original"] > 4


def test_sections_default_to_eight_bars_and_report_silence(track):
    late = tone(57)
    late[: 4 * RATE] = 0
    result = sections(track(tone(57)), track(late), [(1, 3), (3, 5)])["sections"]
    assert result[0]["silent"] == ["ours"] and "error_db" in result[1]
    assert [row["bars"] for row in sections(track(tone(57)), track(tone(57)))["sections"]] == [[1, 5]]


@pytest.mark.parametrize("bars", [(0, 2), (3, 3), (4, 2)])
def test_impossible_bars_are_refused(track, bars):
    with pytest.raises(AudioError, match="first bar"):
        sections(track(tone(57)), track(tone(57)), [bars])


def test_tuning_and_a_missing_partial(track):
    notes = [{"bar": 1, "beats": 8, "pitch": 57}, {"bar": 3, "beats": 8, "pitch": 57}]
    result = sound(track(tone(57)), track(tone(57, (1, 0.5, 0.35, 0.025), cents=-40)), notes)
    assert result["partials_change"]["mid"][:4] == pytest.approx([0, 0, 0, -20], abs=0.3)
    assert result["partials_change"]["side"] == [None] * 8
    assert [row["cents"] for row in result["notes"]] == [{"original": 0, "ours": -40}] * 2


def test_detuned_voices_widen_the_spread(track):
    voices = (tone(57, cents=-30) + tone(57, cents=30)) / 2
    spread = sound(track(tone(57)), track(voices), [{"bar": 1, "beats": 16, "pitch": 57}])["notes"][0]["spread_cents"]
    assert spread["original"] < 5 and spread["ours"] == pytest.approx(30, abs=3)


def changes(track, original, ours):
    notes = [{"bar": 1 + beat / 4} for beat in range(BARS * 4 - 1)]
    return sound(track(original), track(ours), notes)["after_onset"]["windows"]


def test_a_missing_click_shows_in_the_first_window_alone(track):
    windows = changes(track, hits(), hits(click=0))
    assert windows[0]["mid"][4] < -6
    assert abs(windows[1]["mid"][4]) < 1 and abs(windows[2]["mid"][4]) < 1


def test_what_only_ours_has_is_reported(track):
    row = sections(track(tone(45, (1,))), track(tone(45, (1,)) + tone(84, (1,))), [(1, 5)])["sections"][0]
    assert row["mid"][next(i for i, edge in enumerate(EDGES) if edge > 84) - 1] > 40


def test_mono_noise_and_a_long_tail(track):
    narrow = changes(track, hits(), hits(width=0.05))
    assert abs(narrow[1]["mid"][4]) < 1 and narrow[1]["side"][4] < -20
    longer = changes(track, hits(), hits(tail=10))
    assert longer[3]["mid"][4] > longer[1]["mid"][4] + 3


def test_picture_is_a_png_that_shows_pitch_and_time(track):
    second_half = tone(69, (1,))
    second_half[: 4 * RATE] = 0
    data = picture(track(tone(57, (1,))), track(second_half), 1, 5, 48, 84)
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack_from(">II", data, 16)
    start = data.index(b"IDAT") + 4
    size = struct.unpack(">I", data[start - 8 : start - 4])[0]
    pixels = np.frombuffer(zlib.decompress(data[start : start + size]), np.uint8).reshape(height, width + 1)[:, 1:]
    half, rows = height // 2, (84 - 48) * 5
    upper, lower = pixels[:rows, 26:], pixels[half : half + rows, 26:]
    assert np.argmax(upper[:, 300]) == pytest.approx(rows - 1 - (57 - 48) * 5, abs=2)
    assert np.argmax(lower[:, 900]) == pytest.approx(rows - 1 - (69 - 48) * 5, abs=2)
    assert lower[:, 300].max() == 0
