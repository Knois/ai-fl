"""Reads out of the installed FL how its effects store their knobs, and writes effects.json.

    python -m ai_fl.fl.learn

Needed once after an FL update. FL must not be running: this opens a project of its own with every
effect, turns all knobs in patterns, has FL save and looks which numbers in the file moved along. It
takes some minutes, needs neither the mouse nor the focus, and closes that FL again.
"""

from __future__ import annotations

import json
import random
import struct
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import effects, flp
from .bridge import Bridge, FLError
from .render import executable
from .studio import PRESET_NAME, Plugin, Studio

# Not to be added: Distructor, whose knobs lie where the loaded modules put them, and Fruity Delay Bank, whose presets
# show other times than their numbers say.
EFFECTS = [
    "Fruity Parametric EQ 2", "Fruity Limiter", "Fruity Compressor", "Fruity Soft Clipper",
    "Fruity Multiband Compressor", "Maximus", "Emphasis", "Emphasizer", "Transient Processor",
    "Fruity Reeverb 2", "LuxeVerb", "Fruity Delay 3", "Fruity Delay 2", "Fruity Balance",
    "Fruity Stereo Enhancer", "Fruity Stereo Shaper", "Spreader", "Fruity Send", "Frequency Splitter",
    "Fruity Blood Overdrive", "Fruity Fast Dist", "Fruity WaveShaper", "Fruity Squeeze", "Fruity Filter",
    "Fruity Parametric EQ", "Fruity Peak Controller", "Low Lifter", "Fruity Convolver", "Hyper Chorus",
    "Vintage Chorus", "Fruity Chorus", "Fruity Flanger", "Fruity Phaser", "Vintage Phaser",
    "Frequency Shifter", "Pitch Shifter", "Fruity PanOMatic",
]  # fmt: skip
FIRST_INSERT, SLOTS = 30, 10
BATCH = 60
# Close together at both ends, where some knobs cover a wide range at once.
ENDS = (1 / 512, 1 / 256, 1 / 128, 3 / 128)
PLACES = sorted({round(p, 5) for p in (*(n / 64 for n in range(65)), *ENDS, *(1 - end for end in ENDS))})
# A change reaches the file a moment after FL has acknowledged it.
SETTLE = 1.5
START = 60.0

Place = tuple[int, int]
Pattern = Callable[[int], float]
Points = list[tuple[float, str]]


class Session:
    """An FL of our own with a scratch project."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.process, self.fl = folder, None, None

    def open(self, name: str, states: dict[str, bytes]) -> None:
        self.close()
        self.project = self.folder / f"{name}.flp"
        file = flp.File.load(flp.BASE)
        parts = flp.Parts.of(file)
        chains: dict[int, list[dict[str, Any]]] = {}
        self.places: dict[str, Place] = {}
        for number, effect in enumerate(EFFECTS):
            insert, slot = FIRST_INSERT + number // SLOTS, number % SLOTS
            self.places[effect] = insert, slot
            chains.setdefault(insert, []).append({"plugin": effect, "state": states.get(effect, b"")})
        flp.with_effects(parts, chains)
        parts.join(file).save(self.project)
        self.process = subprocess.Popen(
            [str(executable()), str(self.project)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self.fl = Studio(Bridge())
        self.fl.bridge.connect(wait=START)
        deadline = time.monotonic() + START
        while len(found := self.fl._effects()) < len(EFFECTS) or not self.fl.bridge.connect()["editable"]:
            if time.monotonic() > deadline:
                raise FLError(f"FL Studio loaded only {len(found)} effects")
            time.sleep(1)
        self.plugins = {e: self.fl.plugin(track=t, slot=s + 1) for e, (t, s) in self.places.items()}
        self.knobs = {e: [(n, name.strip()) for n, name in self.fl._names(p)] for e, p in self.plugins.items()}

    def close(self) -> None:
        if self.fl:
            self.fl.bridge.close()
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = self.fl = None

    def turn(self, position: Callable[[str, int], float | None]) -> None:
        """Set knobs by effect and place in its list; None leaves one alone."""
        calls = []
        for effect, plugin in self.plugins.items():
            for index, (number, _) in enumerate(self.knobs[effect]):
                value = position(effect, index)
                if value is not None:
                    calls.append(["plugins", "setParamValue", [value, number, plugin.index, plugin.slot, 0, False]])
        for start in range(0, len(calls), BATCH):
            self.fl._write(*calls[start : start + BATCH])

    def shown(self, effect: str, only: list[int] | None = None) -> list[tuple[float, str]]:
        """Position and text of every knob, or of those at some places in the list."""
        numbers = [number for number, _ in self.knobs[effect]]
        if only is not None:
            numbers = [numbers[index] for index in only]
        found = []
        for start in range(0, len(numbers), BATCH):
            found += self.fl._values(self.plugins[effect], numbers[start : start + BATCH])
        return found

    def saved(self) -> dict[str, bytes]:
        """Have FL save the project, and read the states from the file."""
        time.sleep(SETTLE)
        before = self.project.stat().st_mtime_ns
        save = self.fl._read(["midi", "FPT_Save", []])[0]
        self.fl._write(["transport", "globalTransport", [save, 1]])
        deadline = time.monotonic() + 20
        while self.project.stat().st_mtime_ns == before:
            if time.monotonic() > deadline:
                raise FLError("FL Studio did not save its project")
            time.sleep(0.1)
        time.sleep(0.5)
        place, states = None, {}
        for kind, value in flp.Parts.of(flp.File.load(self.project)).rest:
            if kind == flp.PLACE:
                place = struct.unpack_from("<II", value)
            elif kind == flp.PLUGIN and place:
                states[place], place = value, None
        return {effect: states[where] for effect, where in self.places.items()}


def _patterns(most: int) -> dict[str, Pattern]:
    """Both ends and some positions between, then knob by knob the binary digits of its place in the list.

    Quarters would not do: on a range of 1024 they leave the lowest byte empty, and the next one fits as well.
    """
    result: dict[str, Pattern] = {f"{v:g}": lambda _, v=v: v for v in (0, 1, 0.23, 0.48, 0.79)}
    return result | {f"bit {b}": lambda i, b=b: (i + 1) >> b & 1 for b in range(most.bit_length())}


def _candidates(states: list[bytes], places: list[float], form: str) -> list[tuple[int, float, float, float]]:
    """Offsets whose number goes in step with a knob: offset, value at either end of the knob, error."""
    low, high = places.index(min(places)), places.index(max(places))
    travel = places[high] - places[low]
    found = []
    for at in range(len(states[0]) - struct.calcsize(form) + 1):
        numbers = [struct.unpack_from("<" + form, state, at)[0] for state in states]
        first, last = numbers[low], numbers[high]
        if first == last or not all(abs(n) < 1e9 for n in numbers):
            continue
        slope = (last - first) / travel
        start = first - slope * places[low]
        error = max(abs(start + slope * p - n) for p, n in zip(places, numbers)) / abs(last - first)
        if error < (0.001 if form == "f" else 0.02):
            found.append((at, start, start + slope, error))
    return found


def _layout(states: list[bytes], shown: list[list[tuple[float, str]]], names: list[str]) -> dict[int, list[Any]]:
    """Where each knob lies in the state, by its place in the list."""
    phase, found = None, {}
    for _ in range(2):
        for index, name in enumerate(names):
            places = [row[index][0] for row in shown]
            if max(places) == min(places):
                continue
            for form in "ifHB":
                if hits := _candidates(states, places, form):
                    break
            else:
                continue
            if phase is not None and any(hit[0] % 4 == phase for hit in hits):
                hits = [hit for hit in hits if hit[0] % 4 == phase]
            # A number read one byte too early is 256 times as large and fits as well.
            closest = min(hit[3] for hit in hits)
            at, low, high, _ = max(hit for hit in hits if hit[3] <= closest + 1e-3)
            found[index] = [name, form, at, *((low, high) if form == "f" else (round(low), round(high)))]
        if found:
            phase = Counter(knob[2] % 4 for knob in found.values()).most_common(1)[0][0]
    return found


def _short(points: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """Without the positions inside a stretch that shows the same."""
    return [
        point
        for i, point in enumerate(points)
        if i in (0, len(points) - 1) or not points[i - 1][1] == point[1] == points[i + 1][1]
    ]


def _scales(
    session: Session, start: dict[str, list[float]]
) -> tuple[dict[str, dict[int, Points]], dict[str, dict[int, tuple[int, Points]]]]:
    """What every knob shows along its way, the switches at rest meanwhile.

    And for knobs that show a length in steps while a tempo switch is on: the place of that switch, and what they show then.
    """
    coarse: dict[str, list[list[float]]] = {effect: [] for effect in EFFECTS}
    for step in (0, 0.2, 0.4, 0.6, 0.8, 1):
        session.turn(lambda *_: step)
        for effect in EFFECTS:
            coarse[effect].append([abs(value - step) for value, _ in session.shown(effect)])
    switch = {e: [max(row[i] for row in coarse[e]) > 0.02 for i in range(len(session.knobs[e]))] for e in EFFECTS}
    tempo = {e: [i for i, (_, name) in enumerate(session.knobs[e]) if name.lower() == "tempo sync"] for e in EFFECTS}

    def sample(wanted: Callable[[str, int], bool], on: int | None = None) -> dict[str, dict[int, Points]]:
        """Turn the wanted knobs, with the tempo switch of this number on and everything else as in a new effect."""
        switches = {e: tempo[e][on : on + 1] if on is not None else [] for e in EFFECTS}
        session.turn(lambda e, i: int(i in switches[e]) if i in tempo[e] else start[e][i])
        chosen = {e: [i for i in range(len(session.knobs[e])) if wanted(e, i)] for e in EFFECTS}
        rows: dict[str, list[list[tuple[float, str]]]] = {e: [] for e in EFFECTS}
        for place in PLACES:
            session.turn(lambda e, i: place if wanted(e, i) else None)
            for effect in EFFECTS:
                rows[effect].append(session.shown(effect, chosen[effect]))
        return {
            e: {i: _short([(p, row[n][1]) for p, row in zip(PLACES, rows[e])]) for n, i in enumerate(chosen[e])}
            for e in EFFECTS
        }

    first, rest = sample(lambda e, i: switch[e][i]), sample(lambda e, i: not switch[e][i])
    plain = {e: first[e] | rest[e] for e in EFFECTS}
    synced: dict[str, dict[int, tuple[int, Points]]] = {e: {} for e in EFFECTS}
    for number in range(max(map(len, tempo.values()))):
        there = sample(lambda e, i: len(tempo[e]) > number and not switch[e][i], number)
        for effect in EFFECTS:
            for i, points in there[effect].items():
                if points != plain[effect][i]:
                    synced[effect][i] = tempo[effect][number], points
    return plain, synced


def _sizes(session: Session, effect: str, knobs: list[list[Any]], indexes: list[int], size: int) -> list[int]:
    """The lengths of states whose knobs lie where they do now, told by the presets that come with FL."""
    plugin: Plugin = session.plugins[effect]
    fits: dict[int, bool] = {size: True}
    files, seen = effects.presets(effect), set()
    for _ in files:
        session.fl._write(["plugins", "nextPreset", plugin.address])
        name = session.fl._read(["plugins", "getName", [plugin.index, plugin.slot, PRESET_NAME, -1, False]], soft=True)[0]
        if not name or name in seen or name not in files:
            continue
        seen.add(name)
        data, shown = effects.events(files[name].read_bytes())[effects.STATE], session.shown(effect)
        good = all(
            knob[2] + struct.calcsize(knob[1]) <= len(data)
            and abs(effects._position(data, knob) - shown[index][0]) < 0.03
            for knob, index in zip(knobs, indexes)
        )
        fits[len(data)] = fits.get(len(data), True) and good
    return sorted(length for length, good in fits.items() if good)


def _check(session: Session, learned: dict[str, Any], scales: list[str]) -> None:
    """Write random knobs into a project, see whether FL shows them, and forget those that it does not."""
    chance, wanted, states = random.Random(1), {}, {}
    for effect, known in learned.items():
        wanted[effect] = {knob[0]: chance.random() for knob in known["knobs"]}
        data = bytearray.fromhex(known["state"])
        for name, form, at, low, high, *_ in known["knobs"]:
            number = low + (high - low) * wanted[effect][name]
            struct.pack_into("<" + form, data, at, number if form == "f" else round(number))
        states[effect] = bytes(data)
    session.open("check", states)
    for effect in learned:
        shown, off = session.shown(effect), []
        for (name, form, _, low, high, scale, *_), index in zip(learned[effect]["knobs"], learned[effect].pop("order")):
            # Switches go to their nearest position. Those kept as a fraction are told by what they show.
            switch = form == "f" and 1 < len({text for _, text in json.loads(scales[scale])}) < 12
            if abs(shown[index][0] - wanted[effect][name]) > 0.03 + (0.5 if switch else 0 if form == "f" else 0.5 / abs(high - low)):
                off.append(name)
        learned[effect]["knobs"] = [knob for knob in learned[effect]["knobs"] if knob[0] not in off]
        print(f"{effect}: {len(shown)} knobs" + (f", left out as wrong: {', '.join(off)}" if off else ""), flush=True)


def learn() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ai-fl-learn-") as folder:
        session = Session(Path(folder))
        try:
            session.open("learn", {})
            print("FL Studio has loaded the effects", flush=True)
            default = session.saved()
            first = {effect: session.shown(effect) for effect in EFFECTS}
            start = {effect: [value for value, _ in first[effect]] for effect in EFFECTS}
            states, shown = {e: [] for e in EFFECTS}, {e: [] for e in EFFECTS}
            for pattern in _patterns(max(map(len, session.knobs.values()))).values():
                session.turn(lambda _, i: pattern(i))
                for effect, state in session.saved().items():
                    states[effect].append(state)
                    shown[effect].append(session.shown(effect))
            print("The knobs are turned", flush=True)
            scales: dict[str, int] = {}
            texts, synced = _scales(session, start)
            learned = {}

            def numbered(points: Points) -> int:
                return scales.setdefault(json.dumps(points), len(scales))

            for effect in EFFECTS:
                names = [name for _, name in session.knobs[effect]]
                # Two knobs of one name cannot be told apart by it.
                names = [f"{name} {names[:i].count(name) + 1}" if names.count(name) > 1 else name for i, name in enumerate(names)]
                layout = _layout(states[effect], shown[effect], names)
                if missing := [name for i, name in enumerate(names) if i not in layout]:
                    print(f"{effect}: not found: {', '.join(missing)}", flush=True)
                knobs = list(layout.values())
                sizes = _sizes(session, effect, knobs, list(layout), len(default[effect]))
                for index, knob in layout.items():
                    knob += [numbered(texts[effect][index]), first[effect][index][1]]
                    if index in synced[effect]:
                        switch, points = synced[effect][index]
                        knob += [names[switch], numbered(points)]
                learned[effect] = {"state": default[effect].hex(), "sizes": sizes, "knobs": knobs, "order": list(layout)}
            hello = session.fl.bridge.connect()["fl"]
            _check(session, learned, list(scales))
            return {"fl": hello, "effects": learned, "scales": [json.loads(text) for text in scales]}
        finally:
            session.close()


def main() -> None:
    if subprocess.run(["pgrep", "-x", executable().name], capture_output=True).returncode == 0:
        raise SystemExit("Close FL Studio first: this starts one of its own.")
    result = learn()
    lines = [f'"{key}": ' + json.dumps(result[key], ensure_ascii=False, separators=(",", ":")) for key in result]
    effects.TABLE.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
    print(f"{effects.TABLE}: {len(result['effects'])} effects, {len(result['scales'])} scales")


if __name__ == "__main__":
    main()
