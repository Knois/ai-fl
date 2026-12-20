"""Finds the best values for a few numbers when only trying them tells how good they are."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

import numpy as np

# The share of the tries that is kept for the last steps to the minimum.
POLISH = 0.2


def minimize(
    loss: Callable[[np.ndarray], float], start: np.ndarray, tries: int, seconds: float = math.inf,
    spread: float = 0.18, wide_share: float = 1 / 3,
) -> tuple[float, np.ndarray, int]:
    """The lowest loss over 0..1 in every dimension, where it is, and how many tries it took.

    wide_share of the tries looks everywhere first; without it the start has to be a good one.

    CMA-ES (Hansen, "The CMA Evolution Strategy: A Tutorial"), started from the best of some random points.
    The same arguments always give the same result, unless the time runs out.
    """
    random, size, deadline = np.random.default_rng(1), len(start), time.monotonic() + seconds
    best, done = (math.inf, np.array(start, float)), 0

    def attempt(point: np.ndarray) -> float:
        nonlocal best, done
        done += 1
        value = loss(point)
        if value < best[0]:
            best = (value, point.copy())
        return value

    attempt(best[1])
    wide = int(tries * wide_share)
    # One point in every slice of every dimension.
    for point in (np.argsort(random.random((size, wide)), axis=1).T + random.random((wide, size))) / max(wide, 1):
        if time.monotonic() > deadline:
            return *best, done
        attempt(point)

    count = 4 + int(3 * math.log(size))
    parents = count // 2
    weights = math.log(parents + 0.5) - np.log(np.arange(1, parents + 1))
    weights /= weights.sum()
    mass = 1 / (weights**2).sum()
    learn_path = (4 + mass / size) / (size + 4 + 2 * mass / size)
    learn_step = (mass + 2) / (size + mass + 5)
    rank_one = 2 / ((size + 1.3) ** 2 + mass)
    rank_many = min(1 - rank_one, 2 * (mass - 2 + 1 / mass) / ((size + 2) ** 2 + mass))
    damping = 1 + 2 * max(0, math.sqrt((mass - 1) / (size + 1)) - 1) + learn_step
    expected = math.sqrt(size) * (1 - 1 / (4 * size) + 1 / (21 * size**2))

    centre, shape, step = best[1].copy(), np.eye(size), spread
    path, step_path, generation = np.zeros(size), np.zeros(size), 0
    while done + count <= tries * (1 - POLISH) and time.monotonic() < deadline:
        generation += 1
        values, axes = np.linalg.eigh(shape)
        scale = np.sqrt(np.maximum(values, 1e-14))
        moves = random.standard_normal((count, size)) * scale @ axes.T
        points = centre + step * moves
        inside = np.clip(points, 0, 1)
        # Outside the range the nearest allowed point is tried, and the distance is held against it.
        losses = [attempt(point) for point in inside] + 10 * ((points - inside) ** 2).sum(axis=1)
        chosen = moves[np.argsort(losses)[:parents]]
        move = weights @ chosen
        centre = centre + step * move
        step_path = (1 - learn_step) * step_path + math.sqrt(learn_step * (2 - learn_step) * mass) * (
            axes @ (axes.T @ move / scale)
        )
        length = float(np.linalg.norm(step_path))
        steady = length / math.sqrt(1 - (1 - learn_step) ** (2 * generation)) / expected < 1.4 + 2 / (size + 1)
        path = (1 - learn_path) * path + steady * math.sqrt(learn_path * (2 - learn_path) * mass) * move
        shape = (
            (1 - rank_one - rank_many) * shape
            + rank_one * (np.outer(path, path) + (1 - steady) * learn_path * (2 - learn_path) * shape)
            + rank_many * (chosen.T * weights) @ chosen
        )
        step = min(step * math.exp(learn_step / damping * (length / expected - 1)), 0.5)

    # It can come to rest beside a sharp minimum. Walking from there along the directions it has
    # learned, with ever smaller steps, goes the rest of the way.
    directions, stride = np.linalg.eigh(shape)[1].T, 0.05
    while done < tries and stride > 1e-4:
        before = best[0]
        for direction in directions:
            for way in (stride, -stride):
                if done >= tries or time.monotonic() > deadline:
                    return *best, done
                if attempt(np.clip(best[1] + way * direction, 0, 1)) < before:
                    break
        if best[0] >= before:
            stride /= 2
    return *best, done
