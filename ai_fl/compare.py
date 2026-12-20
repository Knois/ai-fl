"""Measures how our version of a recording differs from it: by section, by sound and as a picture."""

from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import audio
from .audio import NOTES, AudioError

# As MIDI numbers, from 36 Hz to 15 kHz: half octaves, wider at both ends.
EDGES = (26, 36, 42, 48, 54, 60, 66, 72, 78, 84, 90, 96, 102, 110, 120, 131)
# A band this far below the loudest one is not heard; its weight fades out over the last part.
AUDIBLE, FADE = 45.0, 35.0
FLOOR = -120.0

PARTIALS = 8
# Seconds a note must last to have a tone that can be measured.
SHORTEST = 0.02
ONSET_HZ = (60, 120, 250, 500, 1000, 2000, 4000, 8000, 16000)
ONSET_WINDOWS = ((-0.003, 0.02), (0.02, 0.06), (0.06, 0.12), (0.12, 0.3))
EVERYTHING = (0.0, math.inf)
MAX_SECTIONS = 64
MAX_NOTES = 200


@dataclass(frozen=True)
class Grid:
    """Where the bars of a recording are. Bars count from 1 and may be fractions."""

    tempo: float
    first_beat: float = 0.0
    beats: int = 4

    @property
    def bar(self) -> float:
        return self.beats * 60 / self.tempo

    def time(self, bar: float) -> float:
        return self.first_beat + (bar - 1) * self.bar


@dataclass(frozen=True)
class Track:
    """Stereo sound with a grid on it."""

    samples: np.ndarray
    rate: int
    grid: Grid

    @classmethod
    def load(cls, path: Path, grid: Grid, start: float = 0.0, seconds: float | None = None) -> Track:
        samples, info = audio.load(path.expanduser(), start, seconds)
        if not np.isfinite(samples).all():
            raise AudioError(f"{path.name} holds samples that are not numbers; render it again")
        return cls(samples if samples.shape[1] == 2 else np.repeat(samples, 2, axis=1), info.samplerate, grid)

    @property
    def bars(self) -> float:
        """The number of the bar in which the file ends, with its fraction."""
        return 1 + (len(self.samples) / self.rate - self.grid.first_beat) / self.grid.bar

    def piece(self, start: float, seconds: float) -> np.ndarray:
        """Samples from a time in seconds; silence where the file has none."""
        first, count = round(start * self.rate), round(seconds * self.rate)
        inside = self.samples[max(first, 0) : max(first + count, 0)]
        result = np.zeros((count, 2))
        offset = max(-first, 0)
        result[offset : offset + len(inside)] = inside
        return result

    def section(self, begin: float, end: float) -> np.ndarray:
        return self.piece(self.grid.time(begin), (end - begin) * self.grid.bar)


def hz(pitch: float) -> float:
    return 440 * 2 ** ((pitch - 69) / 12)


def note_name(pitch: int) -> str:
    """In FL's octaves, where C5 is 60."""
    return f"{NOTES[pitch % 12]}{pitch // 12}"


def decibels(power: np.ndarray) -> np.ndarray:
    return 10 * np.log10(np.maximum(power, 10 ** (FLOOR / 10)))


def mid_side(samples: np.ndarray) -> np.ndarray:
    """Columns: what both channels share, and what differs."""
    return np.stack([samples.sum(axis=1), samples[:, 0] - samples[:, 1]], axis=1) / 2


def spectrum(samples: np.ndarray, rate: int, seconds: float = 0.19) -> tuple[np.ndarray, np.ndarray]:
    """Mean power of mid and side per bin, scaled so that summing a tone's bins gives its power."""
    size = 2 ** round(math.log2(seconds * rate))
    signal = mid_side(samples)
    # A shorter passage gets a shorter window: filled up with silence it would read too low.
    length = min(size, len(signal))
    window = np.hanning(length)[:, None]
    starts = range(0, len(signal) - length + 1, max(length // 2, 1))
    power = sum(np.abs(np.fft.rfft(signal[i : i + length] * window, size, axis=0)) ** 2 for i in starts)
    return np.fft.rfftfreq(size, 1 / rate), power / len(starts) * 2 / (size * (window**2).sum())


def band_levels(samples: np.ndarray, rate: int, edges: tuple[float, ...] = EDGES) -> np.ndarray:
    """[mid or side, band] in dB."""
    freqs, power = spectrum(samples, rate)
    limits = np.searchsorted(freqs, [hz(edge - 0.5) for edge in edges])
    return decibels(np.array([power[a:b].sum(axis=0) for a, b in zip(limits, limits[1:])]).T)


def _loudest(levels: np.ndarray) -> float:
    return max(float(levels.max()), FLOOR)


def difference(original: np.ndarray, ours: np.ndarray, matched: bool = False) -> tuple[np.ndarray, np.ndarray]:
    """How well levels in dB are heard, as weights 0..1, and ours minus original.

    Everything too quiet to be heard counts as equally quiet. Without that, the side of a mono file
    or a missing partial is 100 dB off and outweighs all the rest.
    Too quiet is measured against the loudest level of the same sound, so that one that is just
    softer differs by the same everywhere. Once ours is `matched` to the level of the original,
    the original is the measure: otherwise too loud would make up for what ours lacks.
    """
    top = _loudest(original)
    own = top if matched else _loudest(ours)
    weights = np.clip((np.maximum(original - top, ours - own) + AUDIBLE) / FADE, 0, 1)
    return weights, np.maximum(ours, own - AUDIBLE) - np.maximum(original, top - AUDIBLE)


def error(original: np.ndarray, ours: np.ndarray, most: float = math.inf, matched: bool = True) -> float:
    """The mean difference by its size and weight, of which no single value counts for more than `most`."""
    weights, off = difference(original, ours, matched)
    return float((np.minimum(np.abs(off), most) * weights).sum() / weights.sum())


def crest(samples: np.ndarray) -> float:
    """Peaks over the mean in dB. A single stray sample does not count."""
    mean = math.sqrt(float((samples**2).mean()))
    return 20 * math.log10(max(float(np.percentile(np.abs(samples).max(axis=1), 99.9)), 1e-9) / max(mean, 1e-9))


def level(samples: np.ndarray) -> float:
    return float(decibels(np.array((samples**2).mean())))


def _shown(values: np.ndarray, weights: np.ndarray) -> list[float | None]:
    return [round(float(v), 1) if w > 0.1 else None for v, w in zip(values, weights)]


def _semitones(original: np.ndarray, ours: np.ndarray, rates: tuple[int, int]) -> dict[str, Any]:
    """The notes whose level is most wrong."""
    # Up to 19 kHz, to know what is loud; above 100 a level is no longer a note.
    pitches, levels = range(16, 136), []
    for samples, rate in zip((original, ours), rates):
        freqs, power = spectrum(samples, rate, 0.75)
        both = power.sum(axis=1)
        limits = np.searchsorted(freqs, [hz(p - 0.5) for p in (*pitches, 136)])
        levels.append(decibels(np.array([both[a:b].sum() for a, b in zip(limits, limits[1:])])))
    off = difference(*levels)[1]
    heard = [
        i for i in np.argsort(off)
        if 36 <= pitches[i] <= 100 and max(own[i] - _loudest(own) for own in levels) > -25
    ]

    def rows(chosen: list[Any]) -> list[dict[str, Any]]:
        return [
            {"note": note_name(pitches[i]), "original_db": round(float(levels[0][i])), "change": round(float(off[i]))}
            for i in chosen
        ]

    return {
        "too_quiet": rows([i for i in heard[:4] if off[i] <= -3]),
        "too_loud": rows([i for i in heard[::-1][:4] if off[i] >= 3]),
    }


def sections(original: Track, ours: Track, bars: list[tuple[float, float]] | None = None) -> dict[str, Any]:
    """Level, dynamics and tone of passages given by their first bar and the bar after the last."""
    if min(original.bars, ours.bars) <= 1:
        raise AudioError("the first beat lies behind the end of the file")
    if not bars:
        end = min(original.bars, ours.bars)
        step = 8 * math.ceil((end - 1) / 8 / MAX_SECTIONS)
        bars = [(b, min(b + step, end)) for b in range(1, max(2, math.ceil(end - 0.05)), step)]
    if len(bars) > MAX_SECTIONS:
        raise AudioError(f"at most {MAX_SECTIONS} sections at a time")
    longest = max(original.bars, ours.bars)
    result, errors, lengths = [], [], []
    for begin, end in bars:
        if not 1 <= begin < end:
            raise AudioError(f"bars {begin:g} to {end:g}: give the first bar and the bar after the last")
        if begin >= longest:
            raise AudioError(f"bar {begin:g} lies behind the end of both files, at bar {longest:.1f}")
        short = [name for name, t in (("original", original), ("ours", ours)) if t.bars < end - 0.05]
        end = min(end, longest)
        pieces = [track.section(begin, end) for track in (original, ours)]
        row: dict[str, Any] = {"bars": [round(begin, 2), round(end, 2)]}
        result.append(row)
        if short:
            row["cut_short"] = short
        if any(level(piece) < audio.SILENCE for piece in pieces):
            row["silent"] = [name for name, piece in zip(("original", "ours"), pieces) if level(piece) < audio.SILENCE]
            continue
        a, b = (band_levels(piece, track.rate) for piece, track in zip(pieces, (original, ours)))
        weights, off = difference(a, b)
        errors.append(error(a, b, matched=False))
        lengths.append(end - begin)
        row |= {
            "error_db": round(errors[-1], 1),
            "level": round(level(pieces[1]) - level(pieces[0]), 1),
            "crest_db": {"original": round(crest(pieces[0]), 1), "ours": round(crest(pieces[1]), 1)},
            "mid": _shown(off[0], weights[0]),
            "side": _shown(off[1], weights[1]),
            **_semitones(*pieces, (original.rate, ours.rate)),
        }
    loud = [audio.loudness(track.samples, track.rate) for track in (original, ours)]
    return {
        "loudness_lufs": {n: round(v, 1) if math.isfinite(v) else None for n, v in zip(("original", "ours"), loud)},
        "mean_error_db": round(float(np.average(errors, weights=lengths)), 2) if errors else None,
        "band_hz": [round(hz(a - 0.5)) for a in EDGES],
        "sections": result,
    }


def tone(
    samples: np.ndarray, rate: int, pitch: int, between: tuple[float, float] = EVERYTHING
) -> tuple[np.ndarray, float, float]:
    """Partial levels [mid or side, partial] in dB, and how many cents the tone is off and spread over.

    The cents are those of the strongest low partial between two frequencies, NaN if none lies there.
    """
    base = hz(pitch)
    if base * 2 ** (70 / 1200) >= rate / 2:
        raise AudioError(f"{note_name(pitch)} is too high for a file of {rate} samples a second")
    # Fine enough for the 140 cents around the fundamental to hold several bins.
    size = 2 ** math.ceil(math.log2(max(4 * len(samples), rate / (0.01 * base))))
    window = np.hanning(len(samples))[:, None]
    power = np.abs(np.fft.rfft(mid_side(samples) * window, size, axis=0)) ** 2
    power *= 2 / (size * (window**2).sum())
    freqs = np.fft.rfftfreq(size, 1 / rate)
    levels, around = np.full((2, PARTIALS), FLOOR), {}
    for number in range(1, PARTIALS + 1):
        if base * number * 2 ** (70 / 1200) >= rate / 2:
            break
        low, high = np.searchsorted(freqs, [base * number * 2 ** (c / 1200) for c in (-70, 70)])
        if between[0] <= base * number <= between[1]:
            around[number - 1] = (low, high)
        levels[:, number - 1] = decibels(power[low:high].sum(axis=0))
    if not around:
        return levels, math.nan, math.nan
    # The fundamental of a thin sound may be noise; its strongest partial still tells the tuning.
    strongest = max(list(around)[:4], key=lambda i: levels[:, i].max())
    low, high = around[strongest]
    both = power[low:high].sum(axis=1)
    cents = 1200 * np.log2(freqs[low:high] / (base * (strongest + 1)))
    centre = float((cents * both).sum() / max(both.sum(), 1e-30))
    spread = math.sqrt(float(((cents - centre) ** 2 * both).sum() / max(both.sum(), 1e-30)))
    return levels, float(cents[np.argmax(both)]), spread


def _onset(samples: np.ndarray, rate: int) -> np.ndarray:
    """[mid or side, band] in dB of one short window."""
    size = 2 ** math.ceil(math.log2(max(len(samples), 0.1 * rate)))
    window = np.hanning(len(samples))[:, None]
    power = np.abs(np.fft.rfft(mid_side(samples) * window, size, axis=0)) ** 2 * 2 / (size * (window**2).sum())
    limits = np.searchsorted(np.fft.rfftfreq(size, 1 / rate), ONSET_HZ)
    return decibels(np.array([power[a:b].sum(axis=0) for a, b in zip(limits, limits[1:])]).T)


def onsets(track: Track, bars: list[float], windows: tuple[tuple[float, float], ...] = ONSET_WINDOWS) -> np.ndarray:
    """[window, mid or side, band]: the median over all hits at these bar positions."""
    return np.median(
        [
            [_onset(track.piece(track.grid.time(bar) + a, b - a), track.rate) for a, b in windows]
            for bar in bars
        ],
        axis=0,
    )


def whole_bands(between: tuple[float, float]) -> np.ndarray:
    """Which bands of onsets() lie between two frequencies."""
    return np.array([between[0] <= a and b <= between[1] for a, b in zip(ONSET_HZ, ONSET_HZ[1:])])


def _weighted(original: np.ndarray, ours: np.ndarray, inside: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """difference() of some columns, as if nothing else were there."""
    weights, off = difference(np.where(inside, original, FLOOR), np.where(inside, ours, FLOOR))
    return weights * inside, off


def _cents(value: float) -> int | None:
    return None if math.isnan(value) else round(value)


def sound(
    original: Track, ours: Track, notes: list[dict[str, Any]], between: tuple[float, float] = EVERYTHING
) -> dict[str, Any]:
    """One part on its own terms, between two frequencies.

    Each note has a bar, and a pitch and length in beats if it has a tone.
    """
    if not 0 < len(notes) <= MAX_NOTES:
        raise AudioError(f"give 1 to {MAX_NOTES} notes")
    tracks, rows, changes = (original, ours), [], []
    for note in notes:
        if note.get("pitch") is None:
            continue
        # The attack and the release are not the tone.
        length = float(note.get("beats", 1)) * original.grid.bar / original.grid.beats
        if length < SHORTEST:
            raise AudioError(f"the note at bar {note['bar']} is too short: give its length in beats")
        pieces = [t.piece(t.grid.time(float(note["bar"])) + 0.15 * length, 0.75 * length) for t in tracks]
        if min(map(level, pieces)) < audio.SILENCE:
            rows.append({"bar": note["bar"], "note": note_name(note["pitch"]), "silent": True})
            continue
        (a, cents_a, spread_a), (b, cents_b, spread_b) = (
            tone(piece, track.rate, note["pitch"], between) for piece, track in zip(pieces, tracks)
        )
        base = hz(note["pitch"])
        inside = np.array([between[0] <= base * number <= between[1] for number in range(1, PARTIALS + 1)])
        weights, off = _weighted(a, b, inside)
        changes.append(np.where(weights > 0.1, off, np.nan))
        rows.append(
            {
                "bar": note["bar"],
                "note": note_name(note["pitch"]),
                "original_mid": [round(float(v)) for v in a[0]],
                "mid": _shown(off[0], weights[0]),
                "side": _shown(off[1], weights[1]),
                "cents": {"original": _cents(cents_a), "ours": _cents(cents_b)},
                "spread_cents": {"original": _cents(spread_a), "ours": _cents(spread_b)},
                # A shorter note blurs its pitch over this many cents.
                "cents_resolution": round(1731 * 2 / (0.75 * length) / base),
            }
        )
    result: dict[str, Any] = {}
    if changes:
        stacked = np.array(changes)
        known = ~np.isnan(stacked).all(axis=0)
        middle = np.full(known.shape, np.nan)
        middle[known] = np.nanmedian(stacked[:, known], axis=0)
        result["partials_change"] = {
            name: [None if np.isnan(v) else round(float(v), 1) for v in row] for name, row in zip(("mid", "side"), middle)
        }
    if rows:
        result["notes"] = rows
    a, b = (onsets(track, [float(note["bar"]) for note in notes]) for track in tracks)
    if silent := [name for name, levels in (("original", a), ("ours", b)) if levels.max() < audio.SILENCE]:
        result["after_onset"] = {"silent": silent}
        return result
    weights, off = _weighted(a, b, whole_bands(between))
    result["after_onset"] = {
        "band_hz": list(ONSET_HZ),
        "windows": [
            {
                "ms": [round(1000 * begin), round(1000 * end)],
                "original_mid": [round(float(v)) for v in a[i, 0]],
                "original_side": [round(float(v)) for v in a[i, 1]],
                "mid": _shown(off[i, 0], weights[i, 0]),
                "side": _shown(off[i, 1], weights[i, 1]),
            }
            for i, (begin, end) in enumerate(ONSET_WINDOWS)
        ],
    }
    return result


# The picture is drawn here, as a plotting library would be the largest dependency of the package.
WIDTH, ROWS_PER_SEMITONE, MARGIN = 1200, 5, 26
RANGE_DB = 55
COLORS = ((0, 0, 4), (81, 18, 124), (183, 55, 121), (252, 137, 97), (252, 253, 191))
# Rows of three pixels, top down, each an octal digit.
GLYPHS = {
    "0": "75557", "1": "26227", "2": "71747", "3": "71717", "4": "55711", "5": "74717", "6": "74757", "7": "71111",
    "8": "75757", "9": "75717", "C": "74447",
}


def _write(canvas: np.ndarray, text: str, top: int, left: int) -> None:
    for place, char in enumerate(text):
        for row, bits in enumerate(GLYPHS[char]):
            for column in range(3):
                if int(bits) >> (2 - column) & 1:
                    y, x = top + 2 * row, left + 2 * (4 * place + column)
                    canvas[y : y + 2, x : x + 2] = 255


def _pitch_rows(samples: np.ndarray, rate: int, low: int, high: int) -> np.ndarray:
    """Level of every pitch row over WIDTH columns, lowest pitch first."""
    signal = samples.mean(axis=1)
    pitches = low + np.arange((high - low) * ROWS_PER_SEMITONE) / ROWS_PER_SEMITONE
    centres = np.linspace(0, len(signal), WIDTH, endpoint=False)
    result = np.empty((len(pitches), WIDTH))
    # Low notes need long windows to be told apart, high ones short windows to show their attack.
    for power in range(11, 16):
        size = 2**power
        wanted = np.clip(np.round(np.log2(rate * 25 / np.array([hz(p) for p in pitches]))), 11, 15) == power
        if not wanted.any():
            continue
        padded = np.concatenate([np.zeros(size // 2), signal, np.zeros(size)])
        window = np.hanning(size)
        bins = np.array([hz(p) for p in pitches[wanted]]) * size / rate
        below = np.minimum(bins.astype(int), size // 2 - 1)
        share = np.clip(bins - below, 0, 1)
        for column, centre in enumerate(centres.astype(int)):
            magnitude = np.abs(np.fft.rfft(padded[centre : centre + size] * window)) / window.sum()
            result[wanted, column] = magnitude[below] * (1 - share) + magnitude[below + 1] * share
    return 20 * np.log10(np.maximum(result, 1e-9))


def picture(original: Track, ours: Track, begin: float, end: float, low: int = 36, high: int = 108) -> bytes:
    """A PNG: the original above, ours below, pitch upwards, bars to the right, on one scale of brightness."""
    if not (1 <= begin < end and 0 <= low < high <= 135):
        raise AudioError("a picture needs a first bar, a later last bar, and a low and a higher pitch")
    rows = (high - low) * ROWS_PER_SEMITONE
    canvas = np.zeros((2 * (rows + MARGIN), WIDTH + MARGIN), np.uint8)
    panels = [_pitch_rows(track.section(begin, end), track.rate, low, high) for track in (original, ours)]
    top_level = max(audio.SILENCE, *(panel.max() for panel in panels))
    for number, panel in enumerate(panels):
        top = number * (rows + MARGIN)
        shade = np.clip((panel - top_level + RANGE_DB) / RANGE_DB, 0, 1)
        # Few shades keep the file small.
        canvas[top : top + rows, MARGIN:] = np.round(shade[::-1] * 60) * 4
        for pitch in range(math.ceil(low / 12) * 12, high, 12):
            line = top + rows - 1 - (pitch - low) * ROWS_PER_SEMITONE
            canvas[line, MARGIN - 5 : MARGIN] = 255
            _write(canvas, f"C{pitch // 12}", max(line - 5, top), 0)
        step = max(1, math.ceil((end - begin) / 16))
        for bar in range(math.ceil(begin), math.ceil(end), step):
            x = MARGIN + int((bar - begin) / (end - begin) * WIDTH)
            canvas[top + rows : top + rows + 6, x] = 255
            _write(canvas, str(bar), top + rows + 9, min(x + 3, WIDTH - 10))
    return _png(canvas)


def _png(pixels: np.ndarray) -> bytes:
    """One byte a pixel, colored by a palette."""
    places = np.linspace(0, 255, len(COLORS))
    palette = np.stack([np.interp(np.arange(256), places, channel) for channel in zip(*COLORS)], axis=1)
    height, width = pixels.shape
    lines = np.concatenate([np.zeros((height, 1), np.uint8), pixels], axis=1).tobytes()

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return b"".join(
        (
            b"\x89PNG\r\n\x1a\n",
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0)),
            chunk(b"PLTE", palette.astype(np.uint8).tobytes()),
            chunk(b"IDAT", zlib.compress(lines, 9)),
            chunk(b"IEND", b""),
        )
    )
