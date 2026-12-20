"""Finds how loud each part of a mix was in a recording, its master clipper included."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from .audio import AudioError
from .compare import Track, audibility, band_levels, crest, decibels, level
from .search import minimize

MAX_PARTS = 24
# How far a part may be moved from where it is, in dB.
REACH = 14.0
# Seconds of sound that every tried mix is measured on, and how long one stretch of it may be.
TOTAL, LONGEST = 45.0, 1.5
SEARCH_SECONDS = 420
LOWEST = 0.3
# A part that has to move this much more than the others usually has the wrong sound.
STANDS_OUT = 8.0
# A part is hardly heard if moving it this far costs less than that even where it matters most.
LOOSE, NOTICED = 4.0, 0.15

# What FL's volume knobs do to the level, measured: position as a share of the unchanged one, and dB.
KNOB = (
    (20 / 128, -26.85), (40 / 128, -19.05), (55 / 128, -14.88), (70 / 128, -11.34), (85 / 128, -8.14),
    (100 / 128, -5.18), (115 / 128, -2.36), (1.0, 0.0), (144 / 128, 2.83), (160 / 128, 5.59),
)
# Full scale of the threshold of Fruity Soft Clipper, and its post gain when it changes nothing.
FULL = 128


def soft_clip(samples: np.ndarray, threshold: float) -> np.ndarray:
    """Fruity Soft Clipper with its threshold as a share of full scale, before the post gain."""
    if threshold >= 1:
        return samples
    size = np.abs(samples)
    room = 1 - threshold
    over = threshold + room * (1 - np.exp(-np.maximum(size - threshold, 0) / room))
    return np.sign(samples) * np.where(size < threshold, size, over)


def clipper_settings(threshold: float, output_db: float) -> tuple[int, int]:
    """The two numbers the plugin stores."""
    return round(threshold * FULL), round(FULL * knob(output_db))


def knob(db: float) -> float:
    """The position of a volume knob that changes the level by this much."""
    return float(np.interp(db, [level for _, level in KNOB], [place for place, _ in KNOB]))


@dataclass
class _Passage:
    """One stretch of the recording and of every part."""

    parts: np.ndarray  # [part, frame, channel]
    bands: np.ndarray  # power of the parts: [part, mid or side, band]
    wanted: np.ndarray  # levels of the original in dB: [mid or side, band]
    crest: float
    level: float


def _passages(original: Track, parts: list[Track]) -> list[_Passage]:
    """Stretches from all over the recording, among them the loudest ones of every part."""
    length = min(original.grid.bar, LONGEST)
    end = math.ceil(min(original.bars, max(part.bars for part in parts)) - 0.05)
    bars = range(1, max(end, 2))
    heard = [bar for bar in bars if level(original.piece(original.grid.time(bar), length)) > -50]
    if not heard:
        raise AudioError("the original is silent where the parts play")
    count = max(1, int(TOTAL / length))
    chosen = {heard[i] for i in np.linspace(0, len(heard) - 1, min(count, len(heard))).astype(int)}
    for part in parts:
        levels = [level(part.piece(part.grid.time(bar), length)) for bar in heard]
        chosen |= {heard[i] for i in np.argsort(levels)[::-1][:2]}
    result = []
    for bar in sorted(chosen):
        target = original.piece(original.grid.time(bar), length)
        pieces = [part.piece(part.grid.time(bar), length) for part in parts]
        powers = [10 ** (band_levels(p, part.rate) / 10) for p, part in zip(pieces, parts)]
        stacked = np.stack(pieces).astype(np.float32)
        result.append(_Passage(stacked, np.stack(powers), band_levels(target, original.rate), crest(target), level(target)))
    return result


def _far(levels: np.ndarray, wanted: np.ndarray) -> float:
    weights = audibility(wanted, levels)
    return float((np.minimum(np.abs(levels - wanted), 12) * weights).sum() / weights.sum())


def balance(original: Track, parts: dict[str, Track], tries: int = 250) -> dict[str, Any]:
    """Volume changes and clipper settings that bring the sum of the parts closest to the original."""
    if not 1 <= len(parts) <= MAX_PARTS:
        raise AudioError(f"give 1 to {MAX_PARTS} parts")
    if len({part.rate for part in parts.values()}) > 1:
        raise AudioError("the parts must have one sample rate")
    tracks, rate = list(parts.values()), next(iter(parts.values())).rate
    passages = _passages(original, tracks)
    size = len(tracks)

    def gains(point: np.ndarray) -> np.ndarray:
        return (point[:size] - 0.5) * 2 * REACH

    # First without the clipper: the power of a sum is nearly the sum of the powers, so that
    # thousands of mixes can be tried without touching a sample.
    powers = np.stack([p.bands for p in passages])
    wanted = np.stack([p.wanted for p in passages])
    base = float(np.mean(wanted.max(axis=(1, 2)) - 10 * np.log10(powers.sum(axis=1).max(axis=(1, 2)))))

    def rough(point: np.ndarray) -> float:
        mixed = decibels(np.einsum("p,bpsk->bsk", 10 ** ((gains(point) + base) / 10), powers))
        return float(np.mean([_far(a, b) for a, b in zip(mixed, wanted)])) + 0.02 * float(np.abs(gains(point)).mean())

    _, start, _ = minimize(rough, np.full(size, 0.5), 400 * size, spread=0.25)

    def mixed(changes: np.ndarray, drive: float, threshold: float) -> list[np.ndarray]:
        factors = 10 ** ((changes + drive) / 20)
        return [soft_clip(np.einsum("p,pfc->fc", factors, p.parts), threshold) for p in passages]

    def rated(sounds: list[np.ndarray]) -> tuple[np.ndarray, float, float]:
        """The loss of every passage, the mean band error and the gain that gives the original's level."""
        levels = [level(sound) for sound in sounds]
        output = float(np.mean([p.level - own for p, own in zip(passages, levels)]))
        errors, losses = [], []
        for sound, own, passage in zip(sounds, levels, passages):
            errors.append(_far(band_levels(sound, rate) + output, passage.wanted))
            losses.append(
                errors[-1] + 0.35 * abs(crest(sound) - passage.crest) + 0.3 * abs(own + output - passage.level)
            )
        return np.array(losses), float(np.mean(errors)), output

    def settings(point: np.ndarray) -> tuple[np.ndarray, float, float]:
        drive = base + (point[size] - 0.5) * 2 * REACH
        return gains(point), drive, LOWEST + point[size + 1] * (1 - LOWEST)

    def loss(point: np.ndarray) -> float:
        return float(rated(mixed(*settings(point)))[0].mean())

    before = rated(mixed(np.zeros(size), 0, 1))[1]
    # The parts may already stand where they belong.
    starts = [np.append(levels, [drive, 0.5]) for levels in (start, np.full(size, 0.5)) for drive in (0.5, 0.65, 0.8)]
    _, best, _ = minimize(loss, min(starts, key=loss), tries, SEARCH_SECONDS, spread=0.06, wide_share=0)
    # The threshold matters least to the loss and lags behind the levels.
    along = [np.append(best[:-1], place) for place in np.linspace(0, 1, 15)]
    changes, drive, threshold = settings(min([best, *along], key=loss))
    reached = rated(mixed(changes, drive, threshold))[0]
    loose = []
    for index, name in enumerate(parts):
        moved = []
        for step in (-LOOSE, LOOSE):
            other = changes.copy()
            other[index] += step
            rise = np.sort(rated(mixed(other, drive, threshold))[0] - reached)
            moved.append(float(rise[-3:].mean()))
        if max(moved) < NOTICED:
            loose.append(name)
    # The search leaves those anywhere, so they go along with the others instead.
    unsure = np.array([name in loose for name in parts])
    middle = float(np.median(changes[~unsure])) if not unsure.all() else 0.0
    changes = np.where(unsure, middle, changes)
    _, error, output = rated(mixed(changes, drive, threshold))
    changes, middle = changes + drive, middle + drive
    return {
        "change_db": {name: round(float(change), 1) for name, change in zip(parts, changes)},
        "master": {"threshold": round(float(threshold), 3), "output_db": round(output, 1)},
        "error_db": round(error, 2),
        "error_before_db": round(before, 2),
        "stands_out": [name for name, change in zip(parts, changes) if abs(change - middle) > STANDS_OUT],
        "hardly_heard": loose,
    }
