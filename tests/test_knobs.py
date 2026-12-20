"""Reading what knobs show, with texts as FL 26.1.3 shows them."""

import math

import pytest

from ai_fl.fl import effects
from ai_fl.fl.bridge import FLError
from ai_fl.fl.knobs import Reading, Scale, readings

CEILING = [(0, "-InfdB"), (0.25, "-24.1dB"), (0.5, "-12.0dB"), (0.75, "-5.0dB"), (1, "0.0dB")]
RATIO = [(0, "1.0:1"), (0.25, "2.0:1"), (0.5, "4.0:1"), (0.75, "8.0:1"), (1, "Inf:1")]
TIME = [(0, "0:00"), (0.25, "1:24"), (0.5, "3:00"), (0.75, "6:12"), (1, "12:00")]
MERGE = [(0, "100% separated"), (0.25, "50% separated"), (0.5, "Original"), (0.75, "50% merged"), (1, "100% merged")]
CUT = [(0, "Off"), (0.01, "20 Hz"), (0.5, "250 Hz"), (1, "3.0 kHz")]
BLEND = [(0, "100% Dry / 0% Wet"), (0.5, "50% Dry / 50% Wet"), (1, "0% Dry / 100% Wet")]
LENGTHS = [(0, "1/32"), (0.25, "1/8"), (0.5, "1/4"), (0.75, "1/2"), (1, "1/1")]
LEVEL = [(0, "-InfdB  0.00"), (0.25, "-20.0dB  0.10"), (0.75, "0.0dB  1.00"), (1, "5.6dB  1.90")]
BARE = [(0, "-oo"), (0.5, "-12.0dB"), (1, "9.5dB")]
SLOPE = [(0, "12 dB"), (0.4, "12 dB"), (0.5, "24 dB"), (1, "24 dB")]


@pytest.mark.parametrize(
    ("text", "ratio", "found"),
    [
        ("-InfdB", True, [(-math.inf, "db", "")]),
        ("-oo   dB", True, [(-math.inf, "db", "")]),
        ("-∞", True, [(-math.inf, "", "")]),
        ("1.2 kHz", True, [(1200, "hz", "")]),
        (".5 sec", True, [(500, "ms", "")]),
        ("4.0:1", True, [(4, "ratio", "")]),
        ("1:4.0", True, [(0.25, "ratio", "")]),
        ("3:24", False, [(3.5, "steps", "")]),
        ("1/4", True, [(0.25, "/", "")]),
        ("1/8T", True, [(0.125, "/", "t")]),
        ("50% left", True, [(50, "%", "left")]),
        ("30% Dry / 70% Wet", True, [(30, "%", "dry"), (70, "%", "wet")]),
        ("0.0dB  1.00", True, [(0, "db", ""), (1, "", "")]),
        ("Low 24", True, [(24, "", "low")]),
        ("440 Hz (A4)", True, [(440, "hz", "a")]),
        ("20,000 Hz", True, [(20000, "hz", "")]),
        ("20 000 Hz", True, [(20000, "hz", "")]),
        ("0,125 sec", True, [(125, "ms", "")]),
        ("\u2212 6 dB", True, [(-6, "db", "")]),
        ("Off", True, []),
    ],
)
def test_readings(text, ratio, found):
    assert readings(text, ratio) == tuple(Reading(*reading) for reading in found)


@pytest.mark.parametrize(
    ("points", "wanted", "place"),
    [
        (CEILING, "-12 dB", 0.5),
        (CEILING, "-8.5 dB", 0.625),
        (CEILING, "-8.5", 0.625),
        (CEILING, "-inf dB", 0),
        # Nothing is known about the way down to silence.
        (CEILING, "-60 dB", 0.125),
        (RATIO, "3:1", 0.375),
        (RATIO, "inf:1", 1),
        (TIME, "3:00", 0.5),
        (TIME, "1:36", 0.25 + 0.25 * 0.25 / 1.5),
        (MERGE, "75% merged", 0.875),
        (MERGE, "50% separated", 0.25),
        (MERGE, "original", 0.5),
        (CUT, "off", 0),
        (CUT, "0.25 kHz", 0.5),
        (BLEND, "0% dry / 100% wet", 1),
        (BLEND, "25% dry / 75% wet", 0.75),
        (LENGTHS, "1/4", 0.5),
        (LENGTHS, "1/1", 1),
        # Both readings of this knob are numbers; the first one counts.
        (LEVEL, "0", 0.75),
        (LEVEL, "-6", 0.25 + 0.5 * 14 / 20),
        (BARE, "-inf dB", 0),
        (BARE, "-inf", 0),
        # Words that were not asked for do not matter as long as there is one such place.
        ([(0, "220 Hz (A3)"), (0.5, "440 Hz (A4)"), (1, "880 Hz (A5)")], "440 Hz", 0.5),
    ],
)
def test_position(points, wanted, place):
    assert Scale("Knob", points).position(wanted) == pytest.approx(place)


@pytest.mark.parametrize(
    ("points", "wanted", "message"),
    [
        (CEILING, "3 dB", "out of reach: it goes from -InfdB to 0.0dB"),
        (CUT, "5 kHz", "out of reach: it goes from 20 Hz to 3.0 kHz"),
        (CUT, "-3 dB", "never shows '-3 dB'; it shows: Off, 20 Hz"),
        (MERGE, "wide", "never shows 'wide'"),
        (MERGE, "50%", "50% could mean several things on a knob that shows 50% separated and 50% merged"),
        (MERGE, "75%", "75% could mean several things on a knob that shows 100% separated and 50% merged"),
        (BLEND, "50%", "50% could mean several things on a knob that shows 50% Dry / 50% Wet"),
        (BLEND, "40%", "40% could mean several things"),
        (TIME, "1/4", "never shows '1/4'; it shows: 0:00, 1:24"),
        (SLOPE, "18 dB", "never shows '18 dB'; it shows: 12 dB, 24 dB"),
        ([(0, ""), (1, "")], "1 kHz", "shows no text to go by; give a position 0..1"),
        ([(n / 99, f"Table {n}") for n in range(100)], "Saw", "Table 99 and more between them"),
    ],
)
def test_impossible_positions(points, wanted, message):
    with pytest.raises(FLError, match=message):
        Scale("Knob", points).position(wanted)


def test_the_middle_of_a_switch_position():
    switch = Scale("Mode", [(0, "Off"), (0.25, "Off"), (0.5, "Low"), (0.75, "Low"), (1, "High")])
    assert switch.position("low") == 0.625


def test_every_text_of_every_effect_is_found():
    for name, known in effects.table()["effects"].items():
        for knob in known["knobs"]:
            for synced in (False, True)[: 2 if len(knob) > 7 else 1]:
                scale = effects._scale(name, knob, synced)
                for text in {text for _, text in scale.points if text}:
                    place = scale.position(text)
                    assert min(scale.points, key=lambda point: abs(point[0] - place))[1] == text, (name, knob[0])
