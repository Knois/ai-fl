"""Measures how an audio file sounds: loudness, spectrum, stereo image, shape over time."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

BANDS = {
    "sub": (20, 60),
    "bass": (60, 150),
    "low_mid": (150, 400),
    "mid": (400, 1000),
    "high_mid": (1000, 3000),
    "presence": (3000, 6000),
    "air": (6000, 20000),
}
NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
MAX_SECONDS = 900
SILENCE = -90.0
SLICES = 16
PARTIALS = 8
# Seconds of the blocks that loudness is gated in, and of a passage: about one drop or chorus.
GATED, PASSAGE = 0.4, 30.0
# Samples to each side that a value between two samples is made from.
PEAK_REACH = 16


class AudioError(ValueError):
    """A file that cannot be measured."""


def _db(power: float) -> float:
    return 10 * math.log10(max(power, 1e-20))


def _note(hz: float) -> str:
    """The nearest note in FL's octaves, where C5 is 60."""
    number = round(69 + 12 * math.log2(hz / 440))
    return f"{NOTES[number % 12]}{number // 12}"


def k_weighting(rate: int) -> list[tuple[np.ndarray, np.ndarray]]:
    """The two biquads of ITU-R BS.1770, which tabulates them only for 48 kHz."""
    k, q = math.tan(math.pi * 1681.974450955533 / rate), 0.7071752369554196
    high = 10 ** (3.999843853973347 / 20)
    band = high**0.4996667741545416
    norm = 1 + k / q + k * k
    shelf = (
        np.array([high + band * k / q + k * k, 2 * (k * k - high), high - band * k / q + k * k]) / norm,
        np.array([1, 2 * (k * k - 1) / norm, (1 - k / q + k * k) / norm]),
    )
    k, q = math.tan(math.pi * 38.13547087602444 / rate), 0.5003270373238773
    norm = 1 + k / q + k * k
    low_cut = (
        np.array([1.0, -2.0, 1.0]),
        np.array([1, 2 * (k * k - 1) / norm, (1 - k / q + k * k) / norm]),
    )
    return [shelf, low_cut]


def _weighted_power(samples: np.ndarray, rate: int) -> np.ndarray:
    """K-weighted power of every sample, summed over the channels."""
    # Filtered through the spectrum, so a block wraps around; both filters die out within the
    # lead-in second, which is dropped.
    lead, step = rate, 30 * rate
    padded = np.concatenate([np.zeros((lead, samples.shape[1])), samples])
    power = np.empty(len(samples))
    for start in range(0, len(samples), step):
        block = padded[start : start + lead + step]
        z = np.exp(-2j * np.pi * np.fft.rfftfreq(len(block)))
        response = np.ones(len(z), complex)
        for b, a in k_weighting(rate):
            response *= (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
        filtered = np.fft.irfft(np.fft.rfft(block, axis=0) * response[:, None], len(block), axis=0)
        power[start : start + step] = (filtered[lead:] ** 2).sum(axis=1)
    return power


def _block_power(samples: np.ndarray, rate: int, seconds: tuple[float, ...]) -> list[np.ndarray]:
    """K-weighted power of blocks that start every 0.1 s, for each length of block."""
    total = np.concatenate([[0.0], np.cumsum(_weighted_power(samples, rate))])
    found = []
    for length in seconds:
        size = min(len(samples), round(length * rate))
        starts = np.arange(0, len(samples) - size + 1, round(0.1 * rate))
        found.append((total[starts + size] - total[starts]) / size)
    return found


def _integrated(blocks: np.ndarray) -> float:
    for gate in (lambda: 10 ** ((-70 + 0.691) / 10), lambda: blocks.mean() / 10):
        blocks = blocks[blocks > gate()]
        if not len(blocks):
            return -math.inf
    return -0.691 + _db(blocks.mean())


def loudness(samples: np.ndarray, rate: int) -> float:
    """Integrated loudness in LUFS with the gating of BS.1770; -inf for silence."""
    return _integrated(*_block_power(samples, rate, (GATED,)))


def true_peak(samples: np.ndarray) -> float:
    """The highest level of the curve through the samples, looked up at four times the rate as in BS.1770."""
    reach = np.arange(1 - PEAK_REACH, PEAK_REACH + 1)
    highest = float(np.abs(samples).max())
    for between in (0.25, 0.5, 0.75):
        away = reach - between
        kernel = np.sinc(away) * np.cos(np.pi * away / (2 * PEAK_REACH)) ** 2
        for channel in samples.T:
            # "valid", because the start of an excerpt is not a jump from silence.
            highest = max(highest, float(np.abs(np.convolve(channel, kernel, "valid")).max()))
    return highest


def _spectrum(samples: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Frequencies, power per channel and the real cross-power of the first and last channel."""
    size = 2 ** math.ceil(math.log2(0.35 * rate))
    if len(samples) < size:
        samples = np.concatenate([samples, np.zeros((size - len(samples), samples.shape[1]))])
    window = np.hanning(size)[:, None]
    power, cross = np.zeros((size // 2 + 1, samples.shape[1])), np.zeros(size // 2 + 1)
    for start in range(0, len(samples) - size + 1, size // 2):
        bins = np.fft.rfft(samples[start : start + size] * window, axis=0)
        power += np.abs(bins) ** 2
        cross += (bins[:, 0] * bins[:, -1].conj()).real
    return np.fft.rfftfreq(size, 1 / rate), power, cross


def _centroid(freqs: np.ndarray, power: np.ndarray) -> float:
    audible = (freqs >= 20) & (freqs <= 20000)
    return float((freqs[audible] * power[audible]).sum() / max(power[audible].sum(), 1e-20))


def _partials(freqs: np.ndarray, power: np.ndarray) -> list[dict[str, Any]]:
    """The strongest peaks, at least a semitone apart."""
    level = 10 * np.log10(np.maximum(power, 1e-20))
    peaks = np.flatnonzero((level[1:-1] > level[:-2]) & (level[1:-1] >= level[2:])) + 1
    peaks = [i for i in peaks[np.argsort(-level[peaks])] if 20 <= freqs[i] <= 20000]
    found: list[tuple[float, float]] = []
    for i in peaks:
        # A parabola through the neighbours: a tone between two bins reads up to 1.4 dB low.
        left, top, right = map(float, level[i - 1 : i + 2])
        offset = (left - right) / (2 * (left - 2 * top + right))
        hz, height = (int(i) + offset) * float(freqs[1]), top - (left - right) * offset / 4
        if top < level[peaks[0]] - 40 or len(found) == PARTIALS:
            break
        if all(abs(math.log2(hz / other)) > 1 / 12 for other, _ in found):
            found.append((hz, height))
    found.sort(key=lambda peak: -peak[1])
    return [
        {"hz": round(hz, 1), "note": _note(hz), "db": round(height - found[0][1], 1)} for hz, height in found
    ]


def _attack(samples: np.ndarray, rate: int) -> float:
    """Milliseconds from the first audible moment to within 3 dB of the loudest."""
    size = max(1, rate // 100)
    count = max(1, len(samples) // size)
    level = (samples[: count * size] ** 2).sum(axis=1)[: count * size]
    level = np.add.reduceat(level, np.arange(0, len(level), size))
    start = np.argmax(level > level.max() * 1e-4)
    return float(np.argmax(level >= level.max() / 2) - start) * 1000 * size / rate


def load(path: Path, start: float = 0.0, seconds: float | None = None) -> tuple[np.ndarray, Any]:
    """Samples as (frames, 1 or 2 channels), and what soundfile knows about the file."""
    try:
        info = sf.info(path)
        first = round(start * info.samplerate)
        count = info.frames - first if seconds is None else round(seconds * info.samplerate)
        if first >= info.frames:
            raise AudioError(f"{path.name} is only {info.duration:.2f} s long")
        if min(count, info.frames - first) > MAX_SECONDS * info.samplerate:
            raise AudioError(f"{path.name} is too long: measure at most {MAX_SECONDS // 60} minutes at a time")
        samples, _ = sf.read(path, frames=count, start=first, always_2d=True)
    except (sf.LibsndfileError, OSError) as exc:
        raise AudioError(f"cannot read {path}: {exc}") from exc
    if samples.shape[1] > 2:
        raise AudioError(f"{path.name} has {samples.shape[1]} channels; only mono and stereo are supported")
    return samples, info


def analyze(path: Path, start: float = 0.0, seconds: float | None = None) -> dict[str, Any]:
    samples, info = load(path, start, seconds)
    rate = info.samplerate
    result: dict[str, Any] = {
        "file": str(path),
        "format": f"{info.format} {info.subtype}, {rate} Hz, {'stereo' if samples.shape[1] == 2 else 'mono'}",
        "seconds": round(len(samples) / rate, 2),
    }
    peak, mean = float(np.abs(samples).max()), float((samples**2).mean())
    if 20 * math.log10(max(peak, 1e-10)) < SILENCE:
        return result | {"silent": True}

    freqs, power, cross = _spectrum(samples, rate)
    both = power.sum(axis=1)
    audible = (freqs >= 20) & (freqs <= 20000)
    total = max(both[audible].sum(), 1e-20)
    bands = {}
    for name, (low, high) in BANDS.items():
        inside = (freqs >= low) & (freqs < high)
        bands[name] = {"hz": f"{low}-{high}", "db": round(_db(both[inside].sum() / total), 1)}
        if samples.shape[1] == 2:
            scale = math.sqrt(power[inside, 0].sum() * power[inside, 1].sum())
            bands[name]["correlation"] = round(float(cross[inside].sum()) / scale, 2) if scale else 1.0
    rolloff = freqs[audible][np.searchsorted(np.cumsum(both[audible]), 0.95 * total)]

    gated, passages = _block_power(samples, rate, (GATED, PASSAGE))
    lufs = _integrated(gated)
    result["loudness_lufs"] = round(lufs, 1) if math.isfinite(lufs) else None
    if len(passages) > 1:
        loudest = int(np.argmax(passages))
        result["loudest_30s"] = {"lufs": round(-0.691 + _db(passages[loudest]), 1), "at": round(start + loudest / 10, 1)}
    result |= {
        "peak_dbfs": round(20 * math.log10(peak), 1),
        "true_peak_dbtp": round(20 * math.log10(true_peak(samples)), 1),
        "crest_db": round(20 * math.log10(peak) - _db(mean), 1),
        "clipped_samples": int((np.abs(samples) >= 32767 / 32768).sum()),
        "attack_ms": round(_attack(samples, rate)),
        "centroid_hz": round(_centroid(freqs, both)),
        "rolloff_95_hz": round(float(rolloff)),
        "bands": bands,
        "partials": _partials(freqs, both),
    }
    if samples.shape[1] == 2:
        middle, side = samples.sum(axis=1) / 2, (samples[:, 0] - samples[:, 1]) / 2
        result["side_vs_mid_db"] = round(_db(float((side**2).mean())) - _db(float((middle**2).mean())), 1)

    result["over_time"] = []
    edges = np.linspace(0, len(samples), min(SLICES, max(1, int(len(samples) / rate / 0.1))) + 1).astype(int)
    for low, high in zip(edges[:-1], edges[1:]):
        piece = samples[low:high]
        freqs, power, _ = _spectrum(piece, rate)
        level = _db(float((piece**2).mean()))
        result["over_time"].append(
            {
                "at": round(start + low / rate, 2),
                "db": round(level, 1),
                "centroid_hz": round(_centroid(freqs, power.sum(axis=1))) if level > SILENCE else None,
            }
        )
    return result


def difference(base: dict[str, Any], other: dict[str, Any]) -> dict[str, Any] | None:
    """What changed from base to other; None when one of them is silent."""
    if "silent" in base or "silent" in other:
        return None
    result = {
        key: round(other[key] - base[key], 1)
        for key in (
            "loudness_lufs", "peak_dbfs", "true_peak_dbtp", "crest_db", "attack_ms", "centroid_hz", "side_vs_mid_db"
        )
        if base.get(key) is not None and other.get(key) is not None
    }
    if "loudest_30s" in base and "loudest_30s" in other:
        result["loudest_30s_lufs"] = round(other["loudest_30s"]["lufs"] - base["loudest_30s"]["lufs"], 1)
    return result | {"bands_db": {n: round(other["bands"][n]["db"] - base["bands"][n]["db"], 1) for n in BANDS}}
