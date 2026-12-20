"""Finds how loud each part of a mix was in a recording, its master clipper included."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from .audio import AudioError
from .compare import EDGES, Track, band_levels, crest, decibels, error, level
from .search import minimize

MAX_PARTS = 24
# How far a part may be moved from where it is, in dB.
REACH = 14.0
# Seconds of sound that every tried mix is measured on, and how long one stretch of it may be.
TOTAL, LONGEST = 45.0, 1.5
SEARCH_SECONDS = 420
LOWEST = 0.3
# Where the original exceeds the parts by this much more than usual, and has another tone than those
# that play there, something is not rebuilt yet. A part this far below its own loudest does not play.
UNCOVERED, OTHER_TONE, PAUSE = 15.0, 10.0, 30.0
# A band that is further off than this is just wrong, and must not outweigh the others.
FAR = 12.0
# A part that has to move this much more than the others usually has the wrong sound.
STANDS_OUT = 8.0
# A part is hardly heard if moving it this far costs less than that even where it matters most.
LOOSE, NOTICED = 4.0, 0.15

# The bend of FL's volume knobs, and their end as a share of the position that changes nothing.
BEND, KNOB_END = 2.4, 1.25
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
    """The position of a volume knob that changes the level by this much, or its end if that is less."""
    return min(math.log1p(10 ** (db / 20) * math.expm1(BEND)) / BEND, KNOB_END)


def knob_db(place: float) -> float:
    return 20 * math.log10(math.expm1(BEND * place) / math.expm1(BEND)) if place > 0 else -math.inf


@dataclass
class _Passage:
    """One stretch of the recording and of every part."""

    parts: np.ndarray  # [part, frame, channel]
    bands: np.ndarray  # power of the parts: [part, mid or side, band]
    wanted: np.ndarray  # levels of the original in dB: [mid or side, band]
    crest: float
    level: float


def _passages(original: Track, parts: dict[str, Callable[[], Track]]) -> tuple[list[_Passage], int, list[int]]:
    """Stretches of every bar, all over the song, and among them the loudest ones of every part.

    Also the parts' sample rate, and the bars in which only the original plays: nothing there
    tells how loud a part should be.
    """
    bar = original.grid.bar
    share = 1 / math.ceil(bar / LONGEST)
    length = share * bar
    if original.bars < 1 + share:
        raise AudioError("the original ends before its first bar does; check first_beat")
    bars = 1 + share * np.arange(math.floor((original.bars - 0.98) / share))
    target = np.array([level(original.piece(original.grid.time(at), length)) for at in bars])
    # Each part is opened, measured and dropped: together, long stems do not fit into memory.
    own, rates = np.empty((len(parts), len(bars))), set()
    for index, (name, opened) in enumerate(parts.items()):
        part = opened()
        rates.add(part.rate)
        own[index] = [level(part.piece(part.grid.time(at), length)) for at in bars]
        if own[index].max() < -90:
            raise AudioError(f"{name} is silent in the {bars[-1] + share - 1:g} bars of the original; leave it out")
    if len(rates) > 1:
        raise AudioError("the parts must have one sample rate")
    rate = rates.pop()
    ours = decibels((10 ** (own / 10)).sum(axis=0))
    heard = target > -50
    plays = own > own.max(axis=1, keepdims=True) - PAUSE
    if not (heard & plays.any(axis=0)).any():
        raise AudioError("the original is silent where the parts play; check first_beat")
    excess = target - ours
    missing = heard & (excess > np.median(excess[heard & plays.any(axis=0)]) + UNCOVERED)
    asked = np.flatnonzero(missing)
    if len(asked):
        # A part that plays there but is far too quiet has the tone of the original all the same.
        powers = np.zeros((len(asked), 2, len(EDGES) - 1))
        for index, opened in enumerate(parts.values()):
            part = opened()
            for number in np.flatnonzero(plays[index, asked]):
                powers[number] += 10 ** (band_levels(part.piece(part.grid.time(bars[asked[number]]), length), rate) / 10)
        for at, tone in zip(asked, decibels(powers)):
            wanted = band_levels(original.piece(original.grid.time(bars[at]), length), original.rate)
            missing[at] = error(wanted, tone + wanted.max() - tone.max()) > OTHER_TONE
    usable = np.flatnonzero(heard & ~missing)
    count = max(1, int(TOTAL / length))
    chosen = {usable[i] for i in np.linspace(0, len(usable) - 1, min(count, len(usable))).astype(int)}
    for levels in own:
        chosen |= set(usable[np.argsort(levels[usable])[::-1][:2]])
    places = bars[sorted(chosen)]

    frames = round(length * rate)
    sounds = np.empty((len(places), len(parts), frames, 2), np.float32)
    powers = np.empty((len(places), len(parts), 2, len(EDGES) - 1))
    for index, opened in enumerate(parts.values()):
        part = opened()
        for number, at in enumerate(places):
            piece = part.piece(part.grid.time(at), length)
            sounds[number, index], powers[number, index] = piece, 10 ** (band_levels(piece, rate) / 10)
    result = []
    for number, at in enumerate(places):
        piece = original.piece(original.grid.time(at), length)
        wanted = band_levels(piece, original.rate)
        result.append(_Passage(sounds[number], powers[number], wanted, crest(piece), level(piece)))
    return result, rate, sorted({int(at + 0.001) for at in bars[missing]})


def balance(original: Track, parts: dict[str, Callable[[], Track]], tries: int = 250) -> dict[str, Any]:
    """Volume changes and clipper settings that bring the sum of the parts closest to the original.

    The parts are functions that open a track, as all of them at once may be too much.
    """
    if not 1 <= len(parts) <= MAX_PARTS:
        raise AudioError(f"give 1 to {MAX_PARTS} parts")
    passages, rate, uncovered = _passages(original, parts)
    size = len(parts)

    def gains(point: np.ndarray) -> np.ndarray:
        return (point[:size] - 0.5) * 2 * REACH

    # First without the clipper: the power of a sum is nearly the sum of the powers, so that
    # thousands of mixes can be tried without touching a sample.
    powers = np.stack([p.bands for p in passages])
    wanted = np.stack([p.wanted for p in passages])
    base = float(np.median(wanted.max(axis=(1, 2)) - 10 * np.log10(powers.sum(axis=1).max(axis=(1, 2)))))

    def rough(point: np.ndarray) -> float:
        mixed = decibels(np.einsum("p,bpsk->bsk", 10 ** ((gains(point) + base) / 10), powers))
        apart = float(np.mean([error(b, a, FAR) for a, b in zip(mixed, wanted)]))
        return apart + 0.02 * float(np.abs(gains(point)).mean())

    _, start, _ = minimize(rough, np.full(size, 0.5), 400 * size, spread=0.25)

    def mixed(changes: np.ndarray, drive: float, threshold: float) -> list[np.ndarray]:
        factors = 10 ** ((changes + drive) / 20)
        return [soft_clip(np.einsum("p,pfc->fc", factors, p.parts), threshold) for p in passages]

    def rated(sounds: list[np.ndarray], output: float | None = None) -> tuple[np.ndarray, float, float]:
        """The loss of every passage, the mean band error and the output, by default the one that gives the original's level."""
        levels = [level(sound) for sound in sounds]
        if output is None:
            output = float(np.median([p.level - own for p, own in zip(passages, levels)]))
        errors, losses = [], []
        for sound, own, passage in zip(sounds, levels, passages):
            errors.append(error(passage.wanted, band_levels(sound, rate) + output, FAR))
            losses.append(
                errors[-1] + 0.35 * abs(crest(sound) - passage.crest) + 0.3 * abs(own + output - passage.level)
            )
        return np.array(losses), float(np.mean(errors)), output

    def settings(point: np.ndarray) -> tuple[np.ndarray, float, float]:
        drive = base + (point[size] - 0.5) * 2 * REACH
        return gains(point), drive, LOWEST + point[size + 1] * (1 - LOWEST)

    def loss(point: np.ndarray) -> float:
        losses, _, output = rated(mixed(*settings(point)))
        # The knob of the clipper ends there.
        return float(losses.mean()) + max(0.0, output - knob_db(KNOB_END))

    before = rated(mixed(np.zeros(size), 0, 1))[1]
    # The parts may already stand where they belong.
    starts = [np.append(levels, [drive, 0.5]) for levels in (start, np.full(size, 0.5)) for drive in (0.5, 0.65, 0.8)]
    _, best, _ = minimize(loss, min(starts, key=loss), tries, SEARCH_SECONDS, spread=0.06, wide_share=0)
    # The threshold matters least to the loss and lags behind the levels.
    along = [np.append(best[:-1], place) for place in np.linspace(0, 1, 15)]
    changes, drive, threshold = settings(min([best, *along], key=loss))
    reached, _, output = rated(mixed(changes, drive, threshold))
    loose = []
    for index, name in enumerate(parts):
        moved = []
        for step in (-LOOSE, LOOSE):
            other = changes.copy()
            other[index] += step
            # At the same output: another one would make up for a part that is heard alone.
            rise = np.sort(rated(mixed(other, drive, threshold), output)[0] - reached)
            moved.append(float(rise[-3:].mean()))
        if max(moved) < NOTICED:
            loose.append(name)
    # The search leaves those anywhere, so they go along with the others instead.
    unsure = np.array([name in loose for name in parts])
    middle = float(np.median(changes[~unsure])) if not unsure.all() else 0.0
    changes = np.where(unsure, middle, changes)
    sounds = mixed(changes, drive, threshold)
    output = min(rated(sounds)[2], knob_db(KNOB_END))
    _, after, _ = rated(sounds, output)
    changes, middle = changes + drive, middle + drive
    return {
        "change_db": {name: round(float(change), 1) for name, change in zip(parts, changes)},
        "master": {"threshold": round(float(threshold), 3), "output_db": round(output, 1)},
        "error_db": round(after, 2),
        "error_before_db": round(before, 2),
        "stands_out": [name for name, change in zip(parts, changes) if abs(change - middle) > STANDS_OUT],
        "hardly_heard": loose,
        "bars_without_parts": uncovered,
    }
