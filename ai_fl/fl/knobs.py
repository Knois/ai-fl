"""What plugin knobs show, and where a knob has to stand to show something."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from .bridge import FLError

# Position 0..1 and what the knob shows there.
Point = tuple[float, str]

NUMBER = r"(?<![a-z])[-+]?(?:\d+(?:[.,]\d+)?|[.,]\d+|inf|oo|∞)"
WORD = r"[a-z%°]+"
PAIR = re.compile(rf"\s*({NUMBER})\s*:\s*({NUMBER})\s*")
TOKEN = re.compile(rf"(?P<top>\d+)\s*/\s*(?P<bottom>\d+)|(?P<number>{NUMBER})")
SCALES = {"khz": ("hz", 1000.0), "s": ("ms", 1000.0), "sec": ("ms", 1000.0)}
# A synced time reads "3:24": sixteenths of a bar, and 48ths of one.
TICKS = 48
OPTIONS = 40


@dataclass(frozen=True)
class Reading:
    """'50% left' is 50, '%', 'left'; '1.2 kHz' is 1200, 'hz', ''; '1/4' is 0.25, '/', ''."""

    number: float
    unit: str
    words: str = ""

    def like(self, other: Reading) -> bool:
        """Whether other counts the same thing. What this one leaves unsaid may be anything there."""
        # "-oo" comes without a unit.
        unit = self.unit == other.unit or math.isinf(other.number) and not other.unit or math.isinf(self.number)
        return unit and (not self.words or self.words == other.words)

    def fits(self, other: Reading) -> bool:
        return self.like(other) and math.isclose(self.number, other.number)


def _plain(text: str) -> str:
    text = re.sub("[−–]", "-", text.lower())
    text = re.sub(r"^\s*-\s+", "-", text)
    # 20,000 and 20 000, but not 0,125 nor the 0.00 after a level.
    return re.sub(r"(?<![\d.,])[1-9]\d{0,2}(?:[ ,]\d{3})+(?![\d.,])", lambda m: re.sub("[ ,]", "", m[0]), text)


def _number(text: str) -> float:
    return float(re.sub("oo|∞", "inf", text.replace(",", ".")))


@lru_cache(maxsize=4096)
def readings(text: str, ratio: bool = True) -> tuple[Reading, ...]:
    """Every number in a text. 'a:b' is a ratio or a synced time, which it does not tell itself."""
    text = _plain(text)
    if pair := PAIR.fullmatch(text):
        left, right = map(_number, pair.groups())
        if not ratio:
            return (Reading(left + right / TICKS, "steps"),)
        return (Reading(left / right, "ratio"),) if right else ()
    found: list[Reading] = []
    tokens = list(TOKEN.finditer(text))
    for token, after in zip(tokens, [*(t.start() for t in tokens[1:]), len(text)]):
        rest = text[token.end() : after]
        words, unit, factor = re.findall(WORD, rest), "", 1.0
        if token["bottom"]:
            number, unit = int(token["top"]) / max(int(token["bottom"]), 1), "/"
        else:
            number = _number(token["number"])
            if words and rest.lstrip().startswith(words[0]):
                unit, factor = SCALES.get(words[0], (words[0], 1.0))
                words = words[1:]
        if token is tokens[0]:
            words = re.findall(WORD, text[: token.start()]) + words
        found.append(Reading(number * factor, unit, " ".join(words)))
    return tuple(found)


def _ratios(points: list[Point]) -> bool:
    """Whether a:b means a ratio on this knob: those have decimals, synced times have none."""
    pairs = [text for _, text in points if PAIR.fullmatch(text.lower())]
    return any(re.search(r"[.,]|inf|oo|∞", text.lower()) for text in pairs)


def _all_in(wanted: tuple[Reading, ...], shown: tuple[Reading, ...]) -> bool:
    return bool(wanted) and all(any(w.fits(s) for s in shown) for w in wanted)


def _same(one: str, other: str) -> bool:
    return re.sub(r"\s", "", one).lower() == re.sub(r"\s", "", other).lower()


class Scale:
    """What a knob shows at some of its positions, in their order."""

    def __init__(self, name: str, points: list[Point]) -> None:
        self.name, self.points = name, points
        self._ratio = _ratios(points)
        self._shown = [readings(text, self._ratio) for _, text in points]
        # A bare number counts what the knob shows first: "0" on "0.0dB  0.99" is 0 dB.
        units = Counter(shown[0].unit for shown in self._shown if shown and math.isfinite(shown[0].number))
        self._unit = units.most_common(1)[0][0] if units else ""

    def _wanted(self, text: str) -> tuple[Reading, ...]:
        found = readings(text, self._ratio)
        if len(found) == 1 and not found[0].unit and not found[0].words:
            return (Reading(found[0].number, self._unit),)
        return found

    def target(self, wanted: str) -> Reading | None:
        """The number to look for. Of '30% dry / 70% wet' the first will do."""
        return next(iter(self._wanted(wanted)), None)

    def read(self, text: str, target: Reading) -> float | None:
        return next((r.number for r in readings(text, self._ratio) if target.like(r)), None)

    def matches(self, text: str, wanted: str) -> bool:
        """Whether a knob that shows this text shows what is wanted."""
        return _same(text, wanted) or _all_in(self._wanted(wanted), readings(text, self._ratio))

    def settled(self, wanted: str) -> bool:
        """Whether the numbers only rise or only fall all the way, so that more positions would bring none beyond."""
        target = self.target(wanted)
        numbers = [self.read(text, target) for _, text in self.points] if target else [None]
        return None not in numbers and numbers in (sorted(numbers), sorted(numbers, reverse=True))

    def _options(self) -> str:
        options = list(dict.fromkeys(text for _, text in self.points if text))
        shown = options[:: math.ceil(len(options) / OPTIONS)]
        return ", ".join(shown) + (" and more between them" if len(shown) < len(options) else "")

    def _clear(self, wanted: str, target: Reading, places: list[int]) -> None:
        """Refuse '50%' where the knob shows '50% left' and '50% right', or '50% dry / 50% wet'."""
        counted = [{r.words for r in self._shown[i] if target.like(r)} for i in places]
        if any(len(words) > 1 for words in counted) or len(places) > 1 and len(set.union(*counted)) > 1:
            texts = list(dict.fromkeys(self.points[i][1] for i in places))
            raise FLError(f"{self.name}: {wanted} could mean several things on a knob that shows {' and '.join(texts[:2])}")

    def find(self, wanted: str) -> tuple[float, float]:
        """The two known positions between which the knob shows this; twice the same if it does so there."""
        if not any(text for _, text in self.points):
            raise FLError(f"{self.name} shows no text to go by; give a position 0..1")
        found, target = self._wanted(wanted), self.target(wanted)
        hits = [i for i, (_, text) in enumerate(self.points) if _same(text, wanted)]
        if not hits and target:
            hits = [i for i, shown in enumerate(self._shown) if _all_in(found, shown)]
            if len(found) == 1:
                self._clear(wanted, target, hits)
        if hits:
            last = hits[0]
            while last + 1 in hits:
                last += 1
            middle = (self.points[hits[0]][0] + self.points[last][0]) / 2
            return middle, middle
        if target:
            numbers = [self.read(text, target) for _, text in self.points]
            around = [
                i
                for i, (a, b) in enumerate(zip(numbers, numbers[1:]))
                if a is not None and b is not None and min(a, b) < target.number < max(a, b)
            ]
            self._clear(wanted, target, around)
            if around:
                return self.points[around[0]][0], self.points[around[0] + 1][0]
            if known := [(number, text) for number, (_, text) in zip(numbers, self.points) if number is not None]:
                raise FLError(f"{self.name}: {wanted} is out of reach: it goes from {min(known)[1]} to {max(known)[1]}")
        raise FLError(f"{self.name} never shows {wanted!r}; it shows: {self._options()}")

    def position(self, wanted: str) -> float:
        """Where the knob shows this, read between the known positions."""
        low, high = self.find(wanted)
        if low == high:
            return low
        texts = dict(self.points)
        before, after = (sum(text == texts[end] for text in texts.values()) for end in (low, high))
        if before > 1 and after > 1:
            raise FLError(f"{self.name} never shows {wanted!r}; it shows: {self._options()}")
        target = self.target(wanted)
        first, last = self.read(texts[low], target), self.read(texts[high], target)
        if math.isinf(first) or math.isinf(last):
            return (low + high) / 2
        return low + (high - low) * (target.number - first) / (last - first)
