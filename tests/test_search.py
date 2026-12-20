import numpy as np
import pytest

from ai_fl.search import minimize

TARGET = np.array([0.8, 0.15, 0.5, 0.62])


def narrow_valley(point):
    """Good only along a slanted line, so that the numbers have to be moved together."""
    off = point - TARGET
    return 100 * (off[0] + off[1]) ** 2 + (off[0] - off[1]) ** 2 + 5 * off[2] ** 2 + off[3] ** 2


def test_finds_numbers_that_depend_on_each_other():
    value, point, tries = minimize(narrow_valley, np.full(4, 0.5), 400)
    assert point == pytest.approx(TARGET, abs=0.03)
    assert value == narrow_valley(point) and tries <= 400


def test_stays_inside_and_reaches_the_edge():
    seen = []
    _, point, _ = minimize(lambda p: seen.append(p.copy()) or float(((p - 1.3) ** 2).sum()), np.full(2, 0.5), 150)
    assert point == pytest.approx([1, 1], abs=0.02)
    assert np.min(seen) >= 0 and np.max(seen) <= 1


def test_the_start_is_a_candidate_and_time_is_kept():
    value, point, tries = minimize(lambda p: float(abs(p - 0.5).sum()), np.full(3, 0.5), 100)
    assert value == 0 and (point == 0.5).all()
    assert minimize(narrow_valley, np.full(4, 0.5), 10_000, seconds=0)[2] == 1
