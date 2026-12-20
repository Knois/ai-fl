"""Estimates tempo and key of a recording, and turns a sung or played line into notes."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from .audio import NOTES, AudioError, load

# How much each semitone above the tonic is heard. Notes outside the scale weigh next to nothing, which
# finds the scale far more often than the usual profiles from listening tests.
MAJOR = np.array([5, 0.5, 3.5, 0.5, 4.5, 4, 0.5, 4.5, 0.5, 3.5, 0.5, 3.5])
MINOR = np.array([5, 0.5, 3.5, 4.5, 0.5, 4, 0.5, 4.5, 3.5, 0.5, 3.5, 1])
KEY_RANGE = (55.0, 1000.0)

SLOWEST, FASTEST = 60.0, 200.0
USUAL_TEMPO = 125.0
# The longest file, in seconds, that may be a loop.
LOOP = 60.0

PITCH_RATE = 11025
LOWEST, HIGHEST = 55.0, 1400.0
# How far from periodic a frame may be and still count as a pitch.
VOICED = 0.15
SHORTEST_NOTE = 0.07


def _mono(path: Path, start: float, seconds: float | None) -> tuple[np.ndarray, int]:
    samples, info = load(path, start, seconds)
    return samples.mean(axis=1), info.samplerate


def _frames(signal: np.ndarray, size: int, hop: int) -> np.ndarray:
    if len(signal) < size:
        signal = np.concatenate([signal, np.zeros(size - len(signal))])
    return np.lib.stride_tricks.sliding_window_view(signal, size)[::hop]


def _spectra(signal: np.ndarray, size: int, hop: int) -> np.ndarray:
    frames, window = _frames(signal, size, hop), np.hanning(size)
    # In blocks: a whole song at once would take gigabytes.
    return np.concatenate(
        [np.abs(np.fft.rfft(frames[i : i + 512] * window, axis=1)).astype(np.float32) for i in range(0, len(frames), 512)]
    )


# -- tempo -----------------------------------------------------------------------


def _onsets(signal: np.ndarray, rate: int) -> tuple[np.ndarray, float]:
    """How much new sound starts in every frame, and the frames per second."""
    hop = round(rate / 200)
    spectra = _spectra(signal, 2 ** round(math.log2(rate / 22)), hop)
    level = np.log1p(1000 * spectra / max(float(spectra.max()), 1e-12))
    rise = np.maximum(np.diff(level, axis=0, prepend=level[:1]), 0).sum(axis=1)
    width = round(0.5 * rate / hop)
    average = np.convolve(rise, np.ones(width) / width, "same")
    return np.maximum(rise - average, 0), rate / hop


def tempo(signal: np.ndarray, rate: int) -> list[dict[str, Any]]:
    """Candidates for the tempo, best first; strength compares them with the best.

    Half and double of the best are always among them: both are right for many rhythms.
    """
    onsets, fps = _onsets(signal, rate)
    if len(onsets) < 3 * fps or onsets.max() <= 0:
        return []
    size = 2 ** math.ceil(math.log2(2 * len(onsets)))
    echo = np.fft.irfft(np.abs(np.fft.rfft(onsets, size)) ** 2)[: len(onsets)]
    echo -= np.median(echo[: round(8 * fps)])

    guesses = np.arange(SLOWEST, FASTEST, 0.25)
    # A beat repeats after 1, 2 and 4 beats; a wrong tempo misses at least one of them.
    repeats = np.maximum(
        [np.interp(beats * 60 / guesses * fps, np.arange(len(echo)), echo, right=0) for beats in (1, 2, 4)], 0
    )
    score = np.sqrt(repeats.mean(axis=0) * repeats.min(axis=0))
    score *= np.exp(-0.5 * (np.log2(guesses / USUAL_TEMPO) / 1.2) ** 2)
    if score.max() <= 0:
        return []

    def strength(bpm: float) -> float:
        return float(np.interp(bpm, guesses, score))

    seconds, found = len(signal) / rate, []
    for i in np.argsort(-score):
        if score[i] < 0.2 * score.max() or len(found) == 4:
            break
        if all(abs(guesses[i] / other - 1) > 0.04 for other, _ in found):
            found.append((float(guesses[i]), strength(guesses[i])))
    best = found[0][0]
    for related in (best / 2, best * 2):
        if SLOWEST <= related <= FASTEST and all(abs(related / other - 1) > 0.04 for other, _ in found):
            found.append((related, strength(related)))

    rows = []
    for bpm, height in found:
        exact = _refined(onsets, fps, bpm)
        row: dict[str, Any] = {"bpm": exact, "strength": round(height / found[0][1], 2)}
        bars = seconds * exact / 240
        # A loop is cut to whole bars, which hardly happens by chance.
        if seconds < LOOP and round(bars) >= 1 and abs(bars - round(bars)) < 0.01:
            row["bars"] = round(bars)
        rows.append(row)
    return sorted(rows, key=lambda row: "bars" not in row)


def _refined(onsets: np.ndarray, fps: float, bpm: float) -> float:
    """The tempo near bpm whose pulse stays in step with the onsets over the whole recording."""
    times = np.arange(len(onsets)) / fps
    guesses = np.arange(bpm * 0.985, bpm * 1.015, 0.02)
    strength = [
        sum(abs(np.dot(onsets, np.exp(-2j * np.pi * part * guess / 60 * times))) for part in (1, 2, 4))
        for guess in guesses
    ]
    best = float(guesses[int(np.argmax(strength))])
    # Music is mostly made at whole tempos, and one beat is the most that a short file can tell.
    near = abs(best - round(best)) < max(0.06, 15 / times[-1] / 4)
    return float(round(best)) if near else round(best, 1)


# -- key -------------------------------------------------------------------------


def key(signal: np.ndarray, rate: int) -> list[dict[str, Any]]:
    """Candidates for the key, best first; match is the correlation with a typical piece in it."""
    size = 2 ** round(math.log2(rate / 5))
    power = _spectra(signal, size, size // 2)
    freqs = np.fft.rfftfreq(size, 1 / rate)
    inside = (freqs >= KEY_RANGE[0]) & (freqs <= KEY_RANGE[1])
    power, pitches = power[:, inside], 69 + 12 * np.log2(freqs[inside] / 440)
    # Only peaks: drums and noise fill every bin, and low bins are wider than a semitone.
    peaks = np.zeros_like(power)
    middle = power[:, 1:-1]
    peaks[:, 1:-1] = np.where((middle > power[:, :-2]) & (middle >= power[:, 2:]), middle, 0)
    loud = peaks.max(axis=1, keepdims=True)
    peaks = np.where(peaks > 0.05 * np.maximum(loud, 1e-12), np.sqrt(peaks), 0).sum(axis=0)
    if peaks.sum() <= 0:
        return []
    detune = np.angle(np.dot(peaks, np.exp(2j * np.pi * pitches))) / (2 * np.pi)
    chroma = np.bincount(np.round(pitches - detune).astype(int) % 12, peaks, 12)
    if chroma.std() < 1e-9:
        return []
    matches = [
        (float(np.corrcoef(chroma, np.roll(profile, tonic))[0, 1]), f"{NOTES[tonic]} {mode}")
        for mode, profile in (("major", MAJOR), ("minor", MINOR))
        for tonic in range(12)
    ]
    return [{"key": name, "match": round(match, 2)} for match, name in sorted(matches, reverse=True)[:3]]


def tempo_and_key(path: Path, start: float = 0.0, seconds: float | None = None) -> dict[str, Any]:
    signal, rate = _mono(path, start, seconds)
    return {"file": str(path), "tempo": tempo(signal, rate), "key": key(signal, rate)}


# -- melody ----------------------------------------------------------------------


def _pitch_track(signal: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray, float]:
    """Pitch as a MIDI number (nan where there is none) and level of every frame, after YIN."""
    step = max(1, round(rate / PITCH_RATE))
    if step > 1:
        # A short average keeps high partials from folding back.
        signal = np.convolve(signal, np.hanning(2 * step + 1) / np.hanning(2 * step + 1).sum(), "same")[::step]
        rate = rate / step
    longest, shortest = round(rate / LOWEST), int(rate / HIGHEST)
    size, hop = 2 * longest, round(rate / 100)
    # Padded so that frame i looks around the moment i * hop.
    padded = np.pad(signal, size)
    frames = _frames(padded, 2 * size, hop)
    near = frames[:, size - hop : size + hop]
    pitches, levels = np.full(len(frames), np.nan), np.sqrt((near**2).mean(axis=1))
    audible = levels > max(levels.max() * 0.03, 1e-5)
    fft = 2 ** math.ceil(math.log2(3 * size))
    for i in np.flatnonzero(audible):
        frame = frames[i]
        energy = np.concatenate([[0.0], np.cumsum(frame**2)])
        match = np.fft.irfft(np.fft.rfft(frame[:size], fft).conj() * np.fft.rfft(frame, fft))[: longest + 2]
        lags = np.arange(longest + 2)
        difference = energy[size] + energy[lags + size] - energy[lags] - 2 * match
        difference[0] = 0
        mean = np.cumsum(difference)[1:] / lags[1:]
        ratio = np.concatenate([[1.0], difference[1:] / np.maximum(mean, 1e-12)])
        low = np.flatnonzero(ratio[shortest : longest + 1] < VOICED)
        if not len(low):
            continue
        lag = shortest + low[0]
        while lag < longest and ratio[lag + 1] < ratio[lag]:
            lag += 1
        left, here, right = ratio[lag - 1 : lag + 2]
        bend = left - 2 * here + right
        exact = lag + (0.5 * (left - right) / bend if bend > 0 else 0)
        pitches[i] = 69 + 12 * math.log2(rate / exact / 440)
    return pitches, levels, rate / hop


def _smooth(pitches: np.ndarray, width: int = 7) -> np.ndarray:
    """A running median that leaves gaps in place."""
    padded = np.pad(pitches, width // 2, constant_values=np.nan)
    windows = np.lib.stride_tricks.sliding_window_view(padded, width)
    result = np.full(len(pitches), np.nan)
    voiced = ~np.isnan(pitches)
    result[voiced] = np.nanmedian(windows[voiced], axis=1)
    return result


def melody(path: Path, bpm: float | None = None, start: float = 0.0, seconds: float | None = None) -> dict[str, Any]:
    """Notes of a single line, in beats when the tempo is given and in seconds otherwise."""
    signal, rate = _mono(path, start, seconds)
    pitches, levels, fps = _pitch_track(signal, rate)
    pitches = _smooth(pitches)
    voiced = pitches[~np.isnan(pitches)]
    if len(voiced) < 5:
        raise AudioError(f"no melody found in {path.name}: it needs a single voice or instrument")
    # Singers rarely hit 440 Hz exactly, but stay true to themselves.
    detune = float(np.angle(np.exp(2j * np.pi * voiced).mean()) / (2 * np.pi))
    pitches = pitches - detune

    spans: list[list[int]] = []
    away = 0
    for i, pitch in enumerate(pitches):
        if np.isnan(pitch):
            away = 0
            continue
        joined = bool(spans) and spans[-1][1] == i
        centre = float(np.median(pitches[spans[-1][0] : i])) if joined else 0.0
        # A slide or vibrato leaves the note for a moment; a new note stays away.
        away = away + 1 if joined and abs(pitch - centre) > 0.65 else 0
        if not joined or away > 0.05 * fps or _struck_again(levels, i, spans[-1][0], fps):
            begin = i - away + 1 if joined and away else i
            if joined:
                spans[-1][1] = begin
            spans.append([begin, i])
            away = 0
        spans[-1][1] = i + 1

    loudest = max(levels[a:b].max() for a, b in spans)
    unit = bpm / 60 if bpm else 1.0
    notes = []
    for a, b in spans:
        if (b - a) / fps < SHORTEST_NOTE:
            continue
        number = int(round(float(np.median(pitches[a:b]))))
        notes.append(
            {
                "pitch": number,
                "name": f"{NOTES[number % 12]}{number // 12}",
                "start": round(a / fps * unit, 3),
                "length": round((b - a) / fps * unit, 3),
                "velocity": round(float(np.clip(0.3 + 0.6 * levels[a:b].max() / loudest, 0.1, 1)), 2),
            }
        )
    return {
        "file": str(path),
        "unit": "beats" if bpm else "seconds",
        "detune_cents": round(100 * detune),
        "notes": notes,
    }


def _struck_again(levels: np.ndarray, i: int, begin: int, fps: float) -> bool:
    """The same pitch played anew: the level jumps after it had sunk."""
    gap = round(0.04 * fps)
    return i - begin > SHORTEST_NOTE * fps and levels[i] > 1.6 * levels[max(i - gap, begin) : i].min()
