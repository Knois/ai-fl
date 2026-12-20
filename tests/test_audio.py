"""Measures synthetic signals whose loudness, spectrum and width are known."""

import math

import numpy as np
import pytest
import soundfile as sf

from ai_fl import audio

RATE = 48000


def sine(hz, seconds=5.0, level=1.0, rate=RATE):
    return level * np.sin(2 * np.pi * hz * np.arange(round(seconds * rate)) / rate)


def noise(seconds=5.0, seed=1):
    return 0.1 * np.random.default_rng(seed).standard_normal(round(seconds * RATE))


def stereo(left, right):
    return np.stack([left, right], axis=1)


@pytest.fixture
def measure(tmp_path):
    def run(samples, rate=RATE, name="sound.wav", **options):
        sf.write(tmp_path / name, samples, rate, subtype="FLOAT")
        return audio.analyze(tmp_path / name, **options)

    return run


def test_filters_match_the_table_in_bs1770():
    (shelf_b, shelf_a), (cut_b, cut_a) = audio.k_weighting(48000)
    assert shelf_b == pytest.approx([1.53512485958697, -2.69169618940638, 1.19839281085285], abs=1e-9)
    assert shelf_a == pytest.approx([1, -1.69065929318241, 0.73248077421585], abs=1e-9)
    assert cut_b == pytest.approx([1, -2, 1])
    assert cut_a == pytest.approx([1, -1.99004745483398, 0.99007225036621], abs=1e-9)


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
def test_reference_tone(rate):
    tone = sine(997, rate=rate)
    assert audio.loudness(stereo(tone, 0 * tone), rate) == pytest.approx(-3.01, abs=0.05)
    assert audio.loudness(stereo(tone, tone), rate) == pytest.approx(0.0, abs=0.05)


def test_filtering_in_blocks_equals_the_recursive_filter():
    signal = noise(33.0)  # longer than one block
    expected = signal
    for b, a in audio.k_weighting(RATE):
        out, x1, x2, y1, y2 = [], 0.0, 0.0, 0.0, 0.0
        for x in expected:
            y = b[0] * x + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
            x1, x2, y1, y2 = x, x1, y, y1
            out.append(y)
        expected = out
    assert audio._weighted_power(signal[:, None], RATE) == pytest.approx(np.square(expected), abs=1e-9)


def test_pauses_do_not_lower_the_loudness():
    tone = sine(997, level=0.1)
    with_pause = np.concatenate([tone, np.zeros(10 * RATE), tone])
    alone = audio.loudness(tone[:, None], RATE)
    assert audio.loudness(with_pause[:, None], RATE) == pytest.approx(alone, abs=0.2)


def test_the_loudest_passage(measure):
    # 6 dB apart: 10 dB and more below the mean, the gate of BS.1770 would drop the quiet parts.
    quiet, loud = sine(997, 40.0, 0.25), sine(997, 35.0, 0.5)
    result = measure(np.concatenate([quiet, loud, quiet]), start=10)
    # A mono sine at full scale has -3.01 LUFS.
    assert result["loudest_30s"]["lufs"] == pytest.approx(-9.0, abs=0.1)
    assert 40 <= result["loudest_30s"]["at"] <= 45.1
    assert result["loudness_lufs"] < -9.5
    assert audio.difference(result, measure(loud))["loudest_30s_lufs"] == 0
    assert "loudest_30s" not in measure(loud[: 20 * RATE])


@pytest.mark.parametrize("rate", [44100, 48000])
# How far the samples of a tone at a quarter of the rate are off its crests, in degrees, and what they reach at most.
@pytest.mark.parametrize(("off", "seen"), [(45, -9.0), (22.5, -6.7)])
def test_peaks_between_the_samples(measure, rate, off, seen):
    hidden = 0.5 * np.cos(np.pi / 2 * np.arange(rate) - np.radians(off))
    result = measure(hidden, rate)
    assert result["peak_dbfs"] == pytest.approx(seen, abs=0.06)
    assert result["true_peak_dbtp"] == pytest.approx(-6.0, abs=0.11)


def test_an_excerpt_does_not_begin_with_a_jump(measure):
    cut = 0.5 * np.cos(2 * np.pi * 100 * np.arange(RATE) / RATE)
    result = measure(cut)
    assert result["true_peak_dbtp"] == result["peak_dbfs"]


def test_tone(measure):
    result = measure(sine(440, level=0.5) + sine(1320, level=0.05))
    # The third harmonic is at its minimum where the tone peaks: 0.5 - 0.05.
    assert result["peak_dbfs"] == pytest.approx(20 * math.log10(0.45), abs=0.06)
    assert [(p["hz"], p["note"]) for p in result["partials"]] == [(440.0, "A5"), (1320.0, "E7")]
    assert result["partials"][1]["db"] == pytest.approx(-20, abs=0.3)
    assert result["bands"]["mid"]["db"] == pytest.approx(0, abs=0.1)
    assert result["bands"]["sub"]["db"] < -60
    assert "side_vs_mid_db" not in result and "correlation" not in result["bands"]["mid"]


def test_balance_does_not_depend_on_level(measure):
    quiet, loud = measure(noise(), name="a.wav"), measure(4 * noise(), name="b.wav")
    change = audio.difference(quiet, loud)
    assert change["loudness_lufs"] == pytest.approx(12.0, abs=0.1)
    assert change["centroid_hz"] == 0
    assert set(change["bands_db"].values()) == {0.0}


def test_stereo(measure):
    low, wide = sine(50, level=0.3), sine(5000, level=0.3)
    result = measure(stereo(low + wide, low - wide))
    assert result["bands"]["sub"]["correlation"] == 1.0
    assert result["bands"]["presence"]["correlation"] == -1.0
    assert result["side_vs_mid_db"] == pytest.approx(0, abs=0.1)
    mono = measure(stereo(low, low))
    assert mono["side_vs_mid_db"] < -100


def test_shape_over_time(measure):
    tone = np.concatenate([np.zeros(RATE), sine(300, 2.0) * np.linspace(0, 1, 2 * RATE), sine(3000, 1.0)])
    result = measure(tone)
    assert result["attack_ms"] == pytest.approx(1400, abs=60)
    first, *_, last = result["over_time"]
    assert first["centroid_hz"] is None
    assert last["centroid_hz"] == pytest.approx(3000, abs=20)
    assert measure(tone, start=3.1, seconds=0.5)["centroid_hz"] == pytest.approx(3000, abs=20)


def test_short_and_silent_sounds(measure):
    click = measure(sine(1000, 0.02))
    assert math.isfinite(click["loudness_lufs"])
    assert len(click["over_time"]) == 1
    silent = measure(np.zeros(RATE))
    assert silent["silent"]
    assert audio.difference(silent, click) is None


def test_clipping_is_counted(measure):
    assert measure(np.clip(sine(100, level=1.5), -1, 1))["clipped_samples"] > 1000
    assert measure(sine(100, level=0.99))["clipped_samples"] == 0


def test_errors(measure, tmp_path):
    (tmp_path / "text.wav").write_text("not audio")
    with pytest.raises(audio.AudioError, match="cannot read"):
        audio.analyze(tmp_path / "text.wav")
    with pytest.raises(audio.AudioError, match="cannot read"):
        audio.analyze(tmp_path / "missing.wav")
    with pytest.raises(audio.AudioError, match="only 1.00 s"):
        measure(sine(100, 1.0), start=2)
    with pytest.raises(audio.AudioError, match="3 channels"):
        measure(np.zeros((100, 3)))
