"""Turns the knobs of a sound until Serum comes closest to a recorded example.

The search runs in one child process that keeps Serum open: starting it takes longer than a
hundred variants. A variant that crashes it ends the search.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

import numpy as np

from .. import compare
from ..audio import AudioError
from ..compare import Grid, Track, audibility
from ..search import minimize
from . import build, catalog, render
from .container import PresetError, read

MAX_VARIED = 8
MAX_NOTES = 24
MAX_TRIES = 1000
MAX_SECONDS = 30
# Loading Serum and the last variant come on top of the search.
SEARCH_SECONDS = 420
TIMEOUT = SEARCH_SECONDS + 90
EDGE = 0.02
# With a bar of one second the grid of compare.py counts plain seconds.
SECONDS = Grid(240.0)


def _holder(sound: dict[str, Any], name: str) -> tuple[dict[str, Any], str]:
    """The part of a description that a name such as filter1.cutoff, fx2.wet or mod1.amount sets."""
    module, _, key = name.partition(".")
    if not key:
        raise PresetError(f"cannot vary {name!r}; name it like filter1.cutoff, fx2.wet or mod1.amount")
    if match := re.fullmatch(r"(fx|mod)(\d+)", module):
        parts, number = sound.get("fx" if match[1] == "fx" else "mods") or [], int(match[2])
        if not 1 <= number <= len(parts):
            raise PresetError(f"cannot vary {name!r}: the sound describes {len(parts)} of these")
        return parts[number - 1], key
    return sound.setdefault(module, {}), key


def _whole(known: catalog.Catalog, sound: dict[str, Any], name: str) -> bool:
    """Whether Serum takes only whole numbers here."""
    module = name.partition(".")[0]
    holder, key = _holder(sound, name)
    if module.startswith("mod"):
        return False
    if module.startswith("fx"):
        wanted = catalog.normalize(str(holder.get("effect", ""))).removeprefix("fx")
        scopes = tuple(k for k in known.fx_types if catalog.normalize(k).removeprefix("fx") == wanted)
    else:
        scopes = build.MODULES.get(module, ("", ()))[1]
    if not scopes:
        raise PresetError(f"cannot vary {name!r}: there is no such module")
    param = known.param(scopes, build.ALIASES.get(key, key))[1]
    return param.integral and param.count >= 20


class Knobs:
    """Places values between 0 and 1 into a description."""

    def __init__(self, known: catalog.Catalog, sound: dict[str, Any], ranges: dict[str, list[float]]) -> None:
        if not 1 <= len(ranges) <= MAX_VARIED:
            raise PresetError(f"vary 1 to {MAX_VARIED} parameters: with more the search finds nothing")
        self.sound, self.ranges = sound, {}
        for name, limits in ranges.items():
            try:
                low, high = map(float, limits)
            except (TypeError, ValueError):
                raise PresetError(f"{name}: give the range as [low, high]") from None
            if not low < high:
                raise PresetError(f"{name}: the range {limits} is empty")
            self.ranges[name] = (low, high, _whole(known, deepcopy(sound), name))

    def values(self, point: np.ndarray) -> dict[str, float]:
        result = {}
        for share, (name, (low, high, whole)) in zip(point, self.ranges.items()):
            value = low + float(share) * (high - low)
            result[name] = float(round(value)) if whole else value
        return result

    def turned(self, values: dict[str, float]) -> dict[str, Any]:
        sound = deepcopy(self.sound)
        for name, value in values.items():
            holder, key = _holder(sound, name)
            holder[key] = value
        return sound

    def start(self) -> np.ndarray:
        """Where the description stands now; the middle of the range for what it leaves out."""
        result = []
        for name, (low, high, _) in self.ranges.items():
            holder, key = _holder(deepcopy(self.sound), name)
            value = holder.get(key)
            number = isinstance(value, (int, float)) and not isinstance(value, bool)
            result.append(min(max((value - low) / (high - low), 0), 1) if number else 0.5)
        return np.array(result)


class Example:
    """What is compared: the sound after each onset, and partials and tuning of the notes with a pitch.

    Only between two frequencies, as other instruments often fill the rest of the example.
    """

    def __init__(self, track: Track, notes: list[dict[str, Any]], low: float, high: float) -> None:
        self.notes, self.low, self.high = notes, low, high
        shortest = min(note["length"] for note in notes)
        self.windows = compare.ONSET_WINDOWS
        if shortest > 0.4:
            self.windows += ((0.3, 0.95 * shortest),)
        self.onsets, self.partials, self.tuning = self._measure(track)

    def _measure(self, track: Track) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        onsets = compare.onsets(track, [1 + note["start"] for note in self.notes], self.windows)
        partials, tuning = [], []
        for note in self.notes:
            if note["tonal"] and note["length"] >= 0.1:
                piece = track.piece(note["start"] + 0.15 * note["length"], 0.75 * note["length"])
                levels, cents, spread = compare.tone(piece, track.rate, note["pitch"])
                heard = [self._inside(compare.hz(note["pitch"]) * n) for n in range(1, levels.shape[1] + 1)]
                partials.append(np.where(heard, levels, compare.FLOOR))
                tuning.append((cents, spread))
        bands = [self._inside(a) and self._inside(b) for a, b in zip(compare.ONSET_HZ, compare.ONSET_HZ[1:])]
        return np.where(bands, onsets, compare.FLOOR), np.array(partials), np.array(tuning)

    def _inside(self, hz: float) -> bool:
        return self.low <= hz <= self.high

    def distance(self, track: Track) -> tuple[float, float]:
        """How far a track is from the example, and the gain in dB that brings it closest."""
        onsets, partials, tuning = self._measure(track)
        pairs = [(self.onsets, onsets)] + ([(self.partials, partials)] if len(partials) else [])
        weights = [audibility(ours, ours) for ours, _ in pairs]
        gain = sum(((ours - other) * w).sum() for (ours, other), w in zip(pairs, weights))
        gain /= sum(w.sum() for w in weights)
        errors = []
        for wanted, other in pairs:
            weight = audibility(wanted, other + gain)
            # Bands left out stand at the floor on both sides, where the gain must not count either.
            apart = np.where(wanted > compare.FLOOR, np.abs(other + gain - wanted), 0)
            errors.append(float((apart * weight).sum() / weight.sum()))
        result = sum(errors) / len(errors)
        if len(tuning):
            # A beating chorus and a dull single voice can have the same bands: 10 cents count as 1 dB.
            result += float(np.minimum(np.abs(tuning - self.tuning), 60).mean()) / 10
        return result, float(gain)


def fit(
    sound: dict[str, Any], ranges: dict[str, list[float]], example: Path, start: float, notes: list[render.Note],
    tonal: bool, tries: int, base: Path | None = None, hz: tuple[float, float] = (20, 20000),
) -> dict[str, Any]:
    if not 1 <= len(notes) <= MAX_NOTES:
        raise PresetError(f"give 1 to {MAX_NOTES} notes of the example")
    if min(note.start for note in notes) < 0 or min(note.length for note in notes) <= 0:
        raise PresetError("a note needs start >= 0 and length > 0")
    if sum(hz[0] <= a and b <= hz[1] for a, b in zip(compare.ONSET_HZ, compare.ONSET_HZ[1:])) < 2:
        raise PresetError(f"hz must take in two whole bands; they lie between {', '.join(map(str, compare.ONSET_HZ))}")
    seconds = max(note.start + note.length for note in notes) + 0.35
    if seconds > MAX_SECONDS:
        raise PresetError(f"an example may last {MAX_SECONDS} seconds")
    # Everything that can be wrong with the request shows here, not after Serum has loaded.
    known = catalog.load()
    knobs = Knobs(known, sound, ranges)
    build.build(known, knobs.turned(knobs.values(knobs.start())), read(base) if base else None)
    try:
        heard = Track.load(example, SECONDS, start, seconds)
    except AudioError as exc:
        raise PresetError(str(exc)) from exc
    if compare.level(heard.samples) < -80:
        raise PresetError(f"{example.name} is silent from {start:g} s on")
    with tempfile.TemporaryDirectory(prefix="ai-fl-") as folder:
        result = Path(folder) / "result.json"
        job = {
            "sound": sound, "ranges": ranges, "example": str(example.expanduser()), "start": start, "seconds": seconds,
            "notes": [vars(note) | {"tonal": tonal} for note in notes], "tries": min(tries, MAX_TRIES),
            "base": str(base) if base else None, "hz": hz, "result": str(result),
        }
        render.run_child("ai_fl.serum.fit", job, TIMEOUT)
        return json.loads(result.read_text())


def _search(job: dict[str, Any], plugin: Any) -> dict[str, Any]:
    known, base = catalog.load(), read(Path(job["base"])) if job["base"] else None
    knobs = Knobs(known, job["sound"], job["ranges"])
    heard = Track.load(Path(job["example"]), SECONDS, job["start"], job["seconds"])
    example = Example(heard, job["notes"], *job["hz"])

    def played(point: np.ndarray) -> Track:
        preset = build.build(known, knobs.turned(knobs.values(point)), base)
        state = render.plugin_state(preset)
        return Track(render.play(plugin, state, job["notes"], job["seconds"]), render.RATE, SECONDS)

    start = knobs.start()
    before = example.distance(played(start))[0]
    _, best, tries = minimize(lambda point: example.distance(played(point))[0], start, job["tries"], SEARCH_SECONDS)
    ours = played(best)
    distance, gain = example.distance(ours)
    values = {name: round(value, 5) for name, value in knobs.values(best).items()}
    rows = [
        {"bar": 1 + note["start"], "beats": 4 * note["length"], "pitch": note["pitch"] if note["tonal"] else None}
        for note in job["notes"]
    ]
    louder = Track(ours.samples * 10 ** (gain / 20), ours.rate, SECONDS)
    report = compare.sound(heard, louder, rows)
    report.pop("notes", None)
    return {
        "distance": round(distance, 2),
        "distance_before": round(before, 2),
        "tries": tries,
        "values": values,
        "at_the_edge": [name for name, share in zip(knobs.ranges, best) if not EDGE < share < 1 - EDGE],
        "gain_db": round(gain, 1),
        "sound": knobs.turned(values),
        "remaining": report,
    }


if __name__ == "__main__":
    _job = json.load(sys.stdin)
    Path(_job["result"]).write_text(json.dumps(_search(_job, render.open_plugin())))
