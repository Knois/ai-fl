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
from ..compare import Grid, Track, error
from ..search import minimize
from . import build, catalog, render
from .container import Preset, PresetError, read

MAX_VARIED = 8
MAX_NOTES = 24
MAX_TRIES = 1000
MAX_SECONDS = 30
# Loading Serum and the last variant come on top of the search.
SEARCH_SECONDS = 420
TIMEOUT = SEARCH_SECONDS + 90
EDGE = 0.02
MAX_GAIN = 70.0
# With a bar of one second the grid of compare.py counts plain seconds.
SECONDS = Grid(240.0)


def _same(key: str) -> str:
    return catalog.normalize(build.ALIASES.get(key, key))


def _holder(sound: dict[str, Any], name: str) -> tuple[dict[str, Any], str]:
    """The part of a description that a name such as filter1.cutoff, fx2.wet or mod1.amount sets.

    A parameter keeps the name it already has there: freq in place of cutoff would be a second entry.
    """
    part, key = _part(sound, name)
    return part, next((known for known in part if _same(known) == _same(key)), key)


def _part(sound: dict[str, Any], name: str) -> tuple[dict[str, Any], str]:
    module, _, key = name.partition(".")
    if not key:
        raise PresetError(f"cannot vary {name!r}; name it like filter1.cutoff, fx2.wet or mod1.amount")
    if match := re.fullmatch(r"(fx|mod)(\d+)", module):
        parts, number = sound.get("fx" if match[1] == "fx" else "mods") or [], int(match[2])
        if not 1 <= number <= len(parts):
            raise PresetError(f"cannot vary {name!r}: the sound describes {len(parts)} of these")
        return parts[number - 1], key
    if module not in build.MODULES:
        raise PresetError(f"cannot vary {name!r}: modules are {', '.join(build.MODULES)}, fx1, fx2, mod1 and so on")
    return sound.setdefault(module, {}), key


def _kind(known: catalog.Catalog, sound: dict[str, Any], name: str) -> tuple[bool, float | None]:
    """Whether Serum takes only whole numbers here, and the value it has where a preset names none, if known."""
    module = name.partition(".")[0]
    holder, key = _holder(sound, name)
    if module.startswith("mod"):
        return False, None
    if module.startswith("lfo") and _same(key) == "rate":
        raise PresetError(f"vary {module}.rate_hz, in Hz")
    if module.startswith("lfo") and key == "rate_hz":
        return False, None
    if module.startswith("fx"):
        wanted = catalog.normalize(str(holder.get("effect", ""))).removeprefix("fx")
        scopes = tuple(k for k in known.fx_types if catalog.normalize(k).removeprefix("fx") == wanted)
        if not scopes:
            raise PresetError(f"cannot vary {name!r}: the sound names no effect there")
    else:
        scopes = build.MODULES[module][1]
    scope, param = known.param(scopes, build.ALIASES.get(key, key))
    return param.integral and param.count >= 20, build.DEFAULTS.get((scope, catalog.normalize(param.key)))


def _stands(sound: dict[str, Any], name: str) -> Any:
    """The value a description gives, None if it gives none."""
    holder, key = _holder(deepcopy(sound), name)
    if key == "rate_hz" and key not in holder:
        # The same speed as serum_read_preset shows it. While it is synced, the number is no Hz.
        rate = next((value for known, value in holder.items() if _same(known) == "rate"), None)
        synced = next((value for known, value in holder.items() if _same(known) == "beatsync"), None)
        return rate if synced == 0 else None
    return holder.get(key)


class Knobs:
    """Places values between 0 and 1 into a description."""

    def __init__(
        self, known: catalog.Catalog, sound: dict[str, Any], ranges: dict[str, list[float]], base: Preset | None = None
    ) -> None:
        if not 1 <= len(ranges) <= MAX_VARIED:
            raise PresetError(f"vary 1 to {MAX_VARIED} parameters: with more the search finds nothing")
        self.sound, self.ranges, self.defaults = sound, {}, {}
        self.below = build.describe(base) if base else {}
        for name, limits in ranges.items():
            try:
                low, high = map(float, limits)
            except (TypeError, ValueError):
                raise PresetError(f"{name}: give the range as [low, high]") from None
            if not low < high:
                raise PresetError(f"{name}: the range {limits} is empty")
            whole, self.defaults[name] = _kind(known, deepcopy(sound), name)
            self.ranges[name] = (low, high, whole)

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
        """Where the description or its base stands now; the middle of the range where nothing says."""
        result = []
        for name, (low, high, _) in self.ranges.items():
            value = _stands(self.sound, name)
            if value is None and not name.startswith(("fx", "mod")):
                value = _stands(self.below, name)
            if value is None:
                value = self.defaults[name]
            number = isinstance(value, (int, float)) and not isinstance(value, bool)
            result.append(min(max((value - low) / (high - low), 0), 1) if number else 0.5)
        return np.array(result)

    def ends(self) -> list[np.ndarray]:
        """The start with one knob after the other at each end of its range."""
        result = []
        for index in range(len(self.ranges)):
            for end in (0.0, 1.0):
                point = self.start()
                point[index] = end
                result.append(point)
        return result

    def at_the_edge(self, point: np.ndarray) -> list[str]:
        reached = self.values(point)
        return [
            name
            for share, (name, (low, high, whole)) in zip(point, self.ranges.items())
            if (reached[name] in (low, high) if whole else not EDGE < share < 1 - EDGE)
        ]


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
        self.levels, self.tuning = self._measure(track)

    def _measure(self, track: Track) -> tuple[list[np.ndarray], np.ndarray]:
        """Levels after the onsets and, if there are any, of the partials; cents and spread of every note."""
        between = (self.low, self.high)
        onsets = compare.onsets(track, [1 + note["start"] for note in self.notes], self.windows)
        partials, tuning = [], []
        for note in self.notes:
            if note["tonal"] and note["length"] >= 0.1:
                piece = track.piece(note["start"] + 0.15 * note["length"], 0.75 * note["length"])
                levels, cents, spread = compare.tone(piece, track.rate, note["pitch"], between)
                tones = compare.hz(note["pitch"]) * np.arange(1, levels.shape[1] + 1)
                partials.append(levels[:, (self.low <= tones) & (tones <= self.high)].ravel())
                tuning.append((cents, spread))
        levels = [onsets[..., compare.whole_bands(between)].ravel(), np.concatenate([[], *partials])]
        return [part for part in levels if len(part)], np.array(tuning).reshape(-1, 2)

    def distance(self, track: Track) -> tuple[float, float]:
        """How far a track is from the example, and the gain in dB that brings it closest."""
        levels, tuning = self._measure(track)
        # What is silent stays silent at any gain. The best gain makes some level fit exactly, as
        # the error is a sum of distances.
        levels = [np.where(part > compare.FLOOR + 1, part, -np.inf) for part in levels]
        gains = [
            (wanted - part)[np.isfinite(part) & (wanted > wanted.max() - compare.AUDIBLE)]
            for wanted, part in zip(self.levels, levels)
        ]
        tried = np.unique(np.round(np.concatenate([[0.0], *gains]), 1))
        tried = tried[np.abs(tried) <= MAX_GAIN]
        errors = [np.mean([error(w, part + gain) for w, part in zip(self.levels, levels)]) for gain in tried]
        best = int(np.argmin(errors))
        result = float(errors[best])
        # Not a number where a file has no partial between the two frequencies.
        off = np.abs(tuning - self.tuning)
        if len(off := off[~np.isnan(off).any(axis=1)]):
            # A beating chorus and a dull single voice can have the same bands. 10 cents out of tune,
            # or of spread, count as 1 dB.
            result += float(np.minimum(off, 60).sum(axis=1).mean()) / 10
        return result, float(tried[best])


def fit(
    sound: dict[str, Any], ranges: dict[str, list[float]], example: Path, start: float, notes: list[render.Note],
    tonal: bool, tries: int, base: Path | None = None, hz: tuple[float, float] = (20, 20000),
) -> dict[str, Any]:
    if not 1 <= len(notes) <= MAX_NOTES:
        raise PresetError(f"give 1 to {MAX_NOTES} notes of the example")
    render.check(notes)
    if compare.whole_bands(hz).sum() < 2:
        raise PresetError(f"hz must take in two whole bands; they lie between {', '.join(map(str, compare.ONSET_HZ))}")
    if tonal and min(note.length for note in notes) < compare.SHORTEST:
        raise PresetError(f"a note under {compare.SHORTEST} s has no pitch to compare; set tonal to false")
    last = max(note.start + note.length for note in notes)
    seconds = last + 0.35
    if seconds > MAX_SECONDS:
        raise PresetError(f"an example may last {MAX_SECONDS} seconds")
    # Everything that can be wrong with the request shows here, not after Serum has loaded.
    known, below = catalog.load(), read(base) if base else None
    build.build(known, sound, below)
    knobs = Knobs(known, sound, ranges, below)
    for point in (knobs.start(), *knobs.ends()):
        build.build(known, knobs.turned(knobs.values(point)), below)
    try:
        heard = Track.load(example, SECONDS, start, seconds)
        if len(heard.samples) / heard.rate < last - 0.02:
            raise PresetError(f"{example.name} ends before the last note does")
        levels = Example(heard, [vars(note) | {"tonal": tonal} for note in notes], *hz).levels
        if max(part.max() for part in levels) < -80:
            raise PresetError(f"{example.name} is silent from {start:g} s on between {hz[0]:g} and {hz[1]:g} Hz")
    except AudioError as exc:
        raise PresetError(str(exc)) from exc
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
    knobs = Knobs(known, job["sound"], job["ranges"], base)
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
    report = compare.sound(heard, louder, rows, tuple(job["hz"]))
    report.pop("notes", None)
    return {
        "distance": round(distance, 2),
        "distance_before": round(before, 2),
        "tries": tries,
        "values": values,
        "at_the_edge": knobs.at_the_edge(best),
        "gain_db": round(gain, 1),
        "sound": knobs.turned(values),
        "remaining": report,
    }


if __name__ == "__main__":
    _job = json.load(sys.stdin)
    Path(_job["result"]).write_text(json.dumps(_search(_job, render.open_plugin())))
