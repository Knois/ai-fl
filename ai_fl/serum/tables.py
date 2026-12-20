"""Makes a wavetable out of a recorded note, so that Serum repeats how its partials move."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from .. import audio
from .container import PresetError

FRAME = 2048
FRAMES = 64
TOP_HZ = 16000
MAX_PARTIALS = 256
MAX_STARTS = 64
# Partials below this level are noise of the recording: they fade out faster than measured.
NOISE = -56.0
SILENT = 10 ** (-70 / 20)
FIELDS = {"file", "pitch", "starts", "seconds"}


def partials(samples: np.ndarray, rate: int, hz: float, starts: list[float], seconds: float) -> np.ndarray:
    """[moment, partial] amplitudes over the first `seconds` of a note, the mean of all its repeats."""
    count = min(int(min(TOP_HZ, rate * 0.45) / hz), MAX_PARTIALS)
    if not count:
        raise PresetError(f"a note of {hz:.0f} Hz is too high for a file of {rate} samples a second")
    numbers = np.arange(1, count + 1)
    # A Hann window of whole periods is blind to all other partials. Two are the shortest that
    # works; three are steadier for the low partials, which matter most.
    result = np.empty((FRAMES, count))
    for chosen, periods in ((numbers <= 6, 3), (numbers > 6, 2)):
        size = round(periods / hz * rate)
        window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)
        kernel = np.exp(-2j * np.pi * hz * np.outer(numbers[chosen], np.arange(size) / rate)) * window / window.sum()
        power = np.zeros((FRAMES, int(chosen.sum())))
        for start in starts:
            for row, offset in enumerate(np.linspace(0, seconds, FRAMES)):
                # Never before the note, or the previous one would be heard in it.
                first = max(round((start + offset) * rate) - size // 2, round(start * rate))
                piece = samples[first : first + size]
                power[row] += (np.abs(kernel @ piece * 2) ** 2).mean(axis=1)
        result[:, chosen] = np.sqrt(power / len(starts))
    return result


def table(levels: np.ndarray) -> np.ndarray:
    """[frame, sample] waves with these partials, the loudest reaching full scale."""
    db = 20 * np.log10(np.maximum(levels / max(levels.max(), 1e-12), 1e-8))
    db = np.where(db < NOISE, NOISE + (db - NOISE) * 2.6, db)
    numbers = np.arange(1, levels.shape[1] + 1)
    # The phases of a saw, so that a full set of partials makes one edge and not a pile of them.
    waves = np.sin(2 * np.pi * np.outer(numbers, np.arange(FRAME) / FRAME) + np.pi * (numbers % 2)[:, None])
    result = 10 ** (db / 20) @ waves
    return (result / np.abs(result).max()).astype(np.float32)


def from_recording(wanted: Any) -> dict[str, Any]:
    """What WTOsc holds for a table of its own, from a description."""
    if not isinstance(wanted, dict) or set(wanted) != FIELDS:
        raise PresetError(f"wavetable_from takes {', '.join(sorted(FIELDS))}")
    try:
        path, pitch, seconds = Path(wanted["file"]).expanduser(), float(wanted["pitch"]), float(wanted["seconds"])
        starts = [float(start) for start in wanted["starts"]]
    except (TypeError, ValueError) as exc:
        raise PresetError(f"wavetable_from: {exc}") from exc
    if not (starts and len(starts) <= MAX_STARTS and min(starts) >= 0 and 0 < seconds <= 20 and 0 <= pitch <= 127):
        raise PresetError(f"wavetable_from needs 1 to {MAX_STARTS} starts and up to 20 seconds, in seconds of the file")
    try:
        changed = path.stat().st_mtime_ns
    except OSError as exc:
        raise PresetError(f"cannot read {path}: {exc}") from exc
    return _measured(path, changed, pitch, tuple(starts), seconds)


# A search builds the same table hundreds of times.
@lru_cache(maxsize=8)
def _measured(path: Path, changed: int, pitch: float, starts: tuple[float, ...], seconds: float) -> dict[str, Any]:
    hz, begin = 440 * 2 ** ((pitch - 69) / 12), min(starts)
    try:
        samples, info = audio.load(path, begin, max(starts) - begin + seconds + 4 / hz)
    except audio.AudioError as exc:
        raise PresetError(str(exc)) from exc
    # Windows of up to three periods: the first begins with the note, the last has the end in its middle.
    if len(samples) / info.samplerate < max(starts) - begin + max(seconds + 1.5 / hz, 3 / hz):
        raise PresetError(f"{path.name} ends before the note at {max(starts):g} s does")
    levels = partials(samples, info.samplerate, hz, [start - begin for start in starts], seconds)
    if levels.max() < SILENT:
        raise PresetError(f"{path.name} is silent at {', '.join(f'{start:g} s' for start in starts[:8])}")
    waves = table(levels)
    return {
        "embeddedWTData": [float(value) for value in waves.ravel()],
        "interpolateAfterLoad": 0,
        "tableDisplayName": path.stem[:40],
    }
