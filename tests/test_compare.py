"""Pairs of synthetic recordings that differ in one known way."""

import struct
import zlib

import numpy as np
import pytest
import soundfile as sf
from mcp.server.mcpserver.exceptions import ToolError

from ai_fl import server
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
    # Down to what can still be heard next to the rest, not to the silence of a mono file.
    assert -45 < min(v for v in row["side"] if v is not None) < -25


def test_width_below_hearing_is_no_error(track):
    quiet = tone(84, (1,)) * 10 ** (-50 / 20)
    almost = np.stack([tone(57) + quiet, tone(57) - quiet], axis=1)
    assert sections(track(tone(57)), track(almost), [(1, 5)])["mean_error_db"] < 0.1


def test_a_passage_shorter_than_the_window_is_measured_at_its_level(track):
    ours = track(tone(57, rate=32000), rate=32000)
    assert sections(track(tone(57)), ours, [(1, 1.1)])["mean_error_db"] < 0.3


def test_crest_reveals_a_clipper(track):
    signal = tone(45) * (1 + np.sin(2 * np.pi * np.arange(BARS * 2 * RATE) / RATE))
    crests = sections(track(np.clip(signal, -0.15, 0.15)), track(signal), [(1, 5)])["sections"][0]["crest_db"]
    assert crests["ours"] - crests["original"] > 4


def test_silence_is_reported(track):
    late = tone(57)
    late[: 4 * RATE] = 0
    result = sections(track(tone(57)), track(late), [(1, 3), (3, 5)])["sections"]
    assert result[0]["silent"] == ["ours"] and "error_db" in result[1]


def bars_of(result):
    return [row["bars"] for row in result["sections"]]


def test_sections_default_to_eight_bars_or_as_many_as_it_takes():
    short = Track(tone(57, seconds=24.0, rate=8000)[:, None].repeat(2, axis=1), 8000, Grid(240))
    assert bars_of(sections(short, short)) == [[1, 9], [9, 17], [17, 25]]
    long = Track(tone(57, seconds=60.0, rate=8000)[:, None].repeat(2, axis=1), 8000, Grid(2400))
    assert bars_of(sections(long, long))[:2] == [[1, 17], [17, 33]]


def test_a_section_beyond_the_end_is_marked(track):
    rows = sections(track(tone(57)), track(tone(57, seconds=5.0)), [(1, 3), (3, 5)])["sections"]
    assert "cut_short" not in rows[0] and rows[1]["cut_short"] == ["ours"]
    (row,) = sections(track(tone(57)), track(tone(57)), [(3, 9)])["sections"]
    assert row["bars"] == [3, 5] and row["cut_short"] == ["original", "ours"] and row["error_db"] == 0
    with pytest.raises(AudioError, match="bar 6 lies behind the end of both files, at bar 5.0"):
        sections(track(tone(57)), track(tone(57)), [(6, 8)])


def test_a_grid_that_misses_the_file_and_broken_samples_are_refused(track):
    with pytest.raises(AudioError, match="first beat"):
        sections(Track(track(tone(57)).samples, RATE, Grid(TEMPO, 20)), track(tone(57)))
    broken = tone(57)
    broken[100] = np.nan
    with pytest.raises(AudioError, match="not numbers"):
        track(broken)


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


@pytest.mark.parametrize("db", [-20, 20])
def test_a_sound_that_is_just_softer_differs_by_the_same_everywhere(track, db):
    """Sounds are compared before their levels are matched."""
    noisy, gain = hits() * 0.1 + tone(57)[:, None] * 0.2, 10 ** (db / 20)
    result = sound(track(noisy), track(noisy * gain), [{"bar": 1, "beats": 4, "pitch": 57}])
    rows = [*result["partials_change"].values(), *(w[side] for w in result["after_onset"]["windows"] for side in ("mid", "side"))]
    row = sections(track(noisy), track(noisy * gain), [(1, 5)])["sections"][0]
    values = [value for row in (*rows, row["mid"], row["side"]) for value in row if value is not None]
    assert len(values) > 50 and values == pytest.approx([db] * len(values), abs=0.11)
    same = sound(track(noisy), track(noisy), [{"bar": 1}])["after_onset"]["windows"]
    softer = result["after_onset"]["windows"]
    assert [[v is None for v in w["mid"]] for w in softer] == [[v is None for v in w["mid"]] for w in same]


def test_notes_nobody_hears_are_not_listed(track):
    hats = np.random.default_rng(1).standard_normal((BARS * 2 * RATE, 2)) * 0.1
    spectrum = np.fft.rfft(hats, axis=0)
    spectrum[np.fft.rfftfreq(len(hats), 1 / RATE) < 5000] = 0
    hats = np.fft.irfft(spectrum, len(hats), axis=0)
    # Louder hats are no note either.
    row = sections(track(hats), track(hats * 2 + tone(45, (1,))[:, None] * 0.002), [(1, 5)])["sections"][0]
    assert row["too_loud"] == row["too_quiet"] == [] and row["level"] == pytest.approx(6, abs=0.1)


def test_the_mean_counts_every_bar_alike(track):
    ours = tone(45, (1,))
    ours[: 2 * RATE] *= 0.1
    result = sections(track(tone(45, (1,))), track(ours), [(1, 2), (2, 5)])
    assert [row["error_db"] for row in result["sections"]] == pytest.approx([20, 0], abs=0.1)
    assert result["mean_error_db"] == pytest.approx(5, abs=0.1)


def test_what_only_ours_has_is_reported(track):
    row = sections(track(tone(45, (1,))), track(tone(45, (1,)) + tone(84, (1,))), [(1, 5)])["sections"][0]
    assert row["mid"][next(i for i, edge in enumerate(EDGES) if edge > 84) - 1] > 40
    assert [note["note"] for note in row["too_loud"]] == ["C7"] and row["too_quiet"] == []


def test_hits_where_nothing_plays_are_no_match(track):
    silent = sound(track(hits()), track(hits()), [{"bar": 8}])["after_onset"]
    assert silent == {"silent": ["original", "ours"]}


def test_frequencies_left_out_of_a_sound_are_not_shown(track):
    result = sound(track(tone(57)), track(tone(57) / 2), [{"bar": 1, "beats": 4, "pitch": 57}], (300, 800))
    assert result["partials_change"]["mid"][:4] == [None, pytest.approx(-6, abs=0.1), pytest.approx(-6, abs=0.1), None]
    assert result["after_onset"]["windows"][3]["mid"][:2] == [None, None]


def test_a_louder_neighbour_outside_the_frequencies_hides_nothing(track):
    """A kick under the snare must not make the snare's own errors inaudible."""
    thump, dull = tone(40, (1,)) * 30, tone(69, (1, 0.5, 0.03, 0.02))
    notes = [{"bar": 1, "beats": 4, "pitch": 69}]
    alone = sound(track(tone(69)), track(dull), notes, (250, 8000))
    thumping = sound(track(tone(69) + thump), track(dull + thump), notes, (250, 8000))
    assert alone["partials_change"]["mid"][2] == pytest.approx(20 * np.log10(0.03 / 0.35), abs=0.2)
    assert thumping["partials_change"]["mid"][:4] == pytest.approx(alone["partials_change"]["mid"][:4], abs=0.5)
    bands = [result["after_onset"]["windows"][3]["mid"][2:5] for result in (alone, thumping)]
    assert bands[1] == pytest.approx(bands[0], abs=1) and min(bands[0]) < -15


def test_notes_that_have_no_tone_to_measure(track):
    recording = track(tone(57, rate=22050), rate=22050)
    with pytest.raises(AudioError, match="too high"):
        sound(recording, recording, [{"bar": 1, "beats": 1, "pitch": 126}])
    with pytest.raises(AudioError, match="beats"):
        sound(recording, recording, [{"bar": 1, "beats": 0, "pitch": 57}])
    low = track(tone(28))
    for beats in (0.2, 0.1):
        assert sound(low, low, [{"bar": 1, "beats": beats, "pitch": 28}])["notes"][0]["cents_resolution"] > 70


@pytest.mark.parametrize("note", [{"beats": 1}, {"bar": 1, "pitch": "H5"}, {"bar": "one"}, {"bar": 1, "length": 1}])
def test_the_tool_names_a_wrong_note(tmp_path, note):
    path = tmp_path / "hits.wav"
    sf.write(path, hits(), RATE)
    with pytest.raises(ToolError, match="^a note needs a bar"):
        server.audio_compare_sound(str(path), str(path), [note], TEMPO, 0.0)


def test_the_tools_compare_files(tmp_path):
    path = tmp_path / "hits.wav"
    sf.write(path, hits(), RATE)
    result = server.audio_compare_sound(str(path), str(path), [{"bar": 1}, {"bar": 2, "pitch": "C5"}], TEMPO, 0.0)
    assert set(result) == {"partials_change", "notes", "after_onset"}
    numbers, image = server.audio_compare(str(path), str(path), TEMPO, 0.0, picture=(1, 3))
    assert numbers["mean_error_db"] == 0 and image.data.startswith(b"\x89PNG")
    with pytest.raises(ToolError, match="cannot read"):
        server.audio_compare(str(path), str(tmp_path / "none.wav"), TEMPO, 0.0)


def test_picture_of_something_the_original_lacks(track):
    nothing = np.zeros(BARS * 2 * RATE)
    data = picture(track(nothing), track(tone(69, (1,))), 1, 3, 48, 84)
    start = data.index(b"IDAT") + 4
    size = struct.unpack(">I", data[start - 8 : start - 4])[0]
    pixels = np.frombuffer(zlib.decompress(data[start : start + size]), np.uint8).reshape(-1, 1227)[:, 27:]
    assert pixels[: (84 - 48) * 5].max() == 0
    assert 0 < np.count_nonzero(pixels[len(pixels) // 2 :][: (84 - 48) * 5, 600]) < 60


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
