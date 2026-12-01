"""
    Copyright (C) 2023 David Gutierrez Avilés and Manuel Jesús Jiménez Navarro

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""
import math
import warnings
from typing import List, Optional, Tuple

import numpy as np
from scipy.optimize import fmin_l_bfgs_b, minimize_scalar
from scipy.special import erfc, erfcx, log_ndtr

from metagen.metaheuristics.gp.encoding import Layout, Slot
from metagen.metaheuristics.gp.regressor import GaussianProcessRegressor

# The logarithm of the expected improvement and how it is maximized over a mixed space follow
# optuna/_gp/acqf.py and optuna/_gp/optim_mixed.py of Optuna 5.1.0 (MIT License, Copyright (c)
# 2018 Preferred Networks, Inc.; its license is in __init__.py): 2048 points of a
# scrambled Sobol sequence, the best of them,
# the best observed point and others picked by roulette as the starts of a local search that
# alternates L-BFGS-B on the continuous dimensions, scaled by their length scales, with a search
# on each discrete dimension, exhaustive up to 16 values or for a category and a line search
# beyond. The gradient Optuna takes from PyTorch is written by hand, and differs from it in one
# place: far below the best (z < -25) the gradient of Optuna's standard_logei comes out NaN from
# PyTorch and its gradient ascent does not move, while here it is the true one. A start that low
# is all but never drawn (the roulette weighs by the acquisition); from every other start the
# local search ends where Optuna's does (test_gaussian_process.py).

_SQRT_HALF = math.sqrt(0.5)
_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_SQRT_HALF_PI = math.sqrt(0.5 * math.pi)
_LOG_SQRT_2PI = math.log(math.sqrt(2.0 * math.pi))
#: Up to how many values a discrete dimension is searched value by value.
_EXHAUSTIVE = 16
_STABILIZING_NOISE = 1e-12


def standard_log_ei(z: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    ``log E[max(0, x + z)]`` for a standard normal ``x``, stable for very negative ``z`` (Eq. 9
    of Ament et al., 2023, https://arxiv.org/abs/2310.20708), and its derivative, ``Phi(z) / ei(z)``.
    """
    z = np.asarray(z, dtype=float)
    with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
        half = 0.5 * z
        value = np.log(half * erfc(-_SQRT_HALF * z) + np.exp(-half * z) * _INV_SQRT_2PI)
        small = z < -25
        if small.any():
            zs = z[small]
            value[small] = (-0.5 * zs * zs - _LOG_SQRT_2PI
                            + np.log1p(_SQRT_HALF_PI * zs * erfcx(-_SQRT_HALF * zs)))
        derivative = np.exp(log_ndtr(z) - value)
    return value, derivative


class LogExpectedImprovement:
    """
    The logarithm of the expected improvement of a regressor over a threshold, on points of a
    layout: a point is set canonical before it is scored, and one whose subsets have a size its
    definition does not allow scores minus infinity.
    """

    def __init__(self, regressor: GaussianProcessRegressor, layout: Layout, threshold: float) -> None:
        self.regressor = regressor
        self.layout = layout
        self.threshold = threshold
        self.length_scales = regressor.length_scales

    def values(self, points: np.ndarray, active: Optional[np.ndarray] = None) -> np.ndarray:
        """
        The score of each point. ``active``, the active dimensions shared by every point, can be
        given when the points differ only in dimensions that do not decide them.
        """
        return self._evaluate(points, None, active)[0]

    def values_and_gradients(self, points: np.ndarray, dimensions: np.ndarray,
                             active: Optional[np.ndarray] = None) -> Tuple[np.ndarray, np.ndarray]:
        """
        The score of each point and its gradient on the given dimensions, zero on a dimension the point leaves
        out. ``active`` is as in :py:meth:`values`.

        :param points: The points to score, one per row.
        :type points: np.ndarray
        :param dimensions: The indices of the dimensions to differentiate on.
        :type dimensions: np.ndarray
        :param active: The active dimensions shared by every point, or None to work them out per point.
        :type active: Optional[np.ndarray]
        :return: The scores, one per point, and the gradients, one row per point and a column per dimension.
        :rtype: Tuple[np.ndarray, np.ndarray]
        """
        values, gradients = self._evaluate(points, dimensions, active)
        assert gradients is not None
        return values, gradients

    def _evaluate(self, points: np.ndarray, dimensions: Optional[np.ndarray], active: Optional[np.ndarray]) \
            -> Tuple[np.ndarray, Optional[np.ndarray]]:
        if active is None:
            canonical, active = self.layout.canonical(points)
        else:
            active = np.broadcast_to(active, points.shape)
            canonical = np.where(active, points, self.layout.neutral)
        mean, variance, mean_gradient, variance_gradient = self.regressor.posterior(canonical, dimensions)
        variance = variance + _STABILIZING_NOISE
        sigma = np.sqrt(variance)
        z = (mean - self.threshold) / sigma
        log_ei, derivative = standard_log_ei(z)
        values = log_ei + np.log(sigma)
        valid = self.layout.valid(canonical)
        values = np.where(valid, values, -np.inf)
        if dimensions is None:
            return values, None
        assert mean_gradient is not None and variance_gradient is not None
        # z = (mean - f0) / sigma; d log sigma = d var / (2 var).
        dz = mean_gradient / sigma[:, None] - (z / (2.0 * variance))[:, None] * variance_gradient
        gradients = derivative[:, None] * dz + variance_gradient / (2.0 * variance)[:, None]
        # A dimension the point leaves out does not move its score.
        gradients = np.where(active[:, dimensions], gradients, 0.0)
        return values, gradients


def _gradient_ascent(acquisition: LogExpectedImprovement, point: np.ndarray, value: float,
                     continuous: np.ndarray, tol: float, active: Optional[np.ndarray] = None) \
        -> Tuple[np.ndarray, float, bool]:
    """L-BFGS-B on the continuous dimensions, each divided by its length scale."""
    if len(continuous) == 0:
        return point, value, False
    scales = acquisition.length_scales[continuous]

    def negative(scaled: np.ndarray) -> Tuple[float, np.ndarray]:
        candidate = point.copy()
        candidate[continuous] = scaled * scales
        values, gradients = acquisition.values_and_gradients(candidate[None, :], continuous, active)
        if not np.isfinite(values[0]):
            return 1e300, np.zeros_like(scaled)
        return -float(values[0]), -gradients[0] * scales

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        scaled, negative_value, info = fmin_l_bfgs_b(negative, point[continuous] / scales,
                                                     bounds=[(0.0, 1.0 / s) for s in scales], m=10, factr=1e7,
                                                     pgtol=math.sqrt(tol), maxfun=15000, maxiter=200, maxls=20)
    if -negative_value > value and info["nit"] > 0:
        updated = point.copy()
        updated[continuous] = scaled * scales
        return updated, -float(negative_value), True
    return point, value, False


def _exhaustive_search(acquisition: LogExpectedImprovement, point: np.ndarray, value: float, dimension: int,
                       choices: np.ndarray, active: Optional[np.ndarray] = None) -> Tuple[np.ndarray, float, bool]:
    if len(choices) == 1:
        return point, value, False
    others = choices[choices != point[dimension]]
    candidates = np.repeat(point[None, :], len(others), axis=0)
    candidates[:, dimension] = others
    values = acquisition.values(candidates, active)
    best = int(np.argmax(values))
    if values[best] > value:
        return candidates[best], float(values[best]), True
    return point, value, False


def _line_search(acquisition: LogExpectedImprovement, point: np.ndarray, value: float, dimension: int,
                 slot: Slot, xtol: float, active: Optional[np.ndarray] = None) -> Tuple[np.ndarray, float, bool]:
    """Brent's method on the acquisition interpolated between the values of the grid of a discrete dimension."""
    size = slot.size
    if size == 1:
        return point, value, False

    def at(i: int) -> float:
        return float(slot.at(np.array([i]))[0])

    current = slot.nearest(point[dimension])
    cache = {current: -value}
    probe = point.copy()
    first, last = at(0), at(size - 1)

    def negative_at(i: int) -> float:
        if i not in cache:
            probe[dimension] = at(i)
            cache[i] = -float(acquisition.values(probe[None, :], active)[0])
        return cache[i]

    def interpolated(x: float) -> float:
        if x < first or x > last:
            return math.inf
        i = slot.nearest(x)
        left, right = (i, i + 1) if at(i) <= x else (i - 1, i)
        left, right = (left, right) if right < size else (size - 2, size - 1)
        left, right = (left, right) if left >= 0 else (0, 1)
        weight = (at(right) - x) / (at(right) - at(left))
        return weight * negative_at(left) + (1.0 - weight) * negative_at(right)

    eps = 1e-12
    result = minimize_scalar(interpolated, bracket=(first - eps, at(current), last + eps), method="brent", tol=xtol)
    best = slot.nearest(float(result.x))
    best_value = -negative_at(best)
    if best != current and best_value > value:
        updated = point.copy()
        updated[dimension] = at(best)
        return updated, best_value, True
    return point, value, False


def _swap_search(acquisition: LogExpectedImprovement, point: np.ndarray, value: float, elements: np.ndarray,
                 active: np.ndarray) -> Tuple[np.ndarray, float, bool]:
    """
    Every swap of an element of a subset for one left out of it, which keeps its size, scored at
    once: the best one if it improves on the point.
    """
    # A subset of a fixed size could not move by changing one element: any such change leaves
    # its size and scores minus infinity, so the subset came only from the Sobol sample (A-15).
    # Optuna has no subsets; the swaps follow the exhaustive search of a category.
    if not active[elements[0]]:
        return point, value, False
    inside = elements[point[elements] >= 0.5]
    outside = elements[point[elements] < 0.5]
    if len(inside) == 0 or len(outside) == 0:
        return point, value, False
    leaving, entering = (pair.ravel() for pair in np.meshgrid(inside, outside, indexing="ij"))
    candidates = np.repeat(point[None, :], len(leaving), axis=0)
    rows = np.arange(len(leaving))
    candidates[rows, leaving] = 0.0
    candidates[rows, entering] = 1.0
    values = acquisition.values(candidates, active)
    best = int(np.argmax(values))
    if values[best] > value:
        return candidates[best], float(values[best]), True
    return point, value, False


def _local_search(acquisition: LogExpectedImprovement, start: np.ndarray, tol: float,
                  max_iterations: int = 100) -> Tuple[np.ndarray, float]:
    """
    From one start, alternate the continuous dimensions, the discrete ones and the swaps of the
    subsets of a fixed size until none of them moves.
    """
    layout = acquisition.layout
    continuous = layout.continuous
    # The elements of a subset of a fixed size move by swaps, not one by one.
    swapped = [np.array(subset.slots, dtype=int) for subset in layout.subsets
               if subset.min_size == subset.max_size]
    in_swaps = {int(slot) for elements in swapped for slot in elements}
    discrete = [int(i) for i in layout.discrete if int(i) not in in_swaps]
    slots = [layout.slots[i] for i in discrete]
    # Searched value by value: a category, or a grid of at most _EXHAUSTIVE values, whose values
    # are listed; any other grid by a line search through it, never built. The smallest gap
    # between two neighbors of the grid, at one of its ends on a logarithmic scale, sets when
    # the line search stops.
    exhaustive = [slot.categorical or slot.size <= _EXHAUSTIVE for slot in slots]
    choices = [slot.choices() if whole else np.empty(0) for slot, whole in zip(slots, exhaustive)]
    xtols = [math.inf if slot.size < 2 else
             min(float(slot.at(np.array([1]))[0] - slot.at(np.array([0]))[0]),
                 float(slot.at(np.array([slot.size - 1]))[0] - slot.at(np.array([slot.size - 2]))[0])) / 4.0
             for slot in slots]
    # Which dimensions of the point are active depends only on the dimensions that decide them:
    # a move along any other one keeps them, and they are worked out again only when one of those
    # moves. Working them out at every score was most of the time of a search on a domain with
    # structures (F-86).
    sources = layout.requirement_sources
    continuous_decides = any(int(i) in sources for i in continuous)
    point = start.copy()
    value = float(acquisition.values(point[None, :])[0])
    fixed = layout.active(point[None, :])[0]
    continuous_kind = -1
    last_changed = continuous_kind
    for _ in range(max_iterations):
        point, value, updated = _gradient_ascent(acquisition, point, value, continuous, tol,
                                                 None if continuous_decides else fixed)
        if updated:
            last_changed = continuous_kind
            if continuous_decides:
                fixed = layout.active(point[None, :])[0]
        for dimension, slot, whole, values, xtol in zip(discrete, slots, exhaustive, choices, xtols):
            if last_changed == dimension:
                return point, value
            decides = dimension in sources
            if whole:
                point, value, updated = _exhaustive_search(acquisition, point, value, dimension, values,
                                                           None if decides else fixed)
            else:
                point, value, updated = _line_search(acquisition, point, value, dimension, slot, xtol,
                                                     None if decides else fixed)
            if updated:
                last_changed = dimension
                if decides:
                    fixed = layout.active(point[None, :])[0]
        for number, elements in enumerate(swapped):
            # The elements of a subset decide no other dimension, so the active ones stay. One
            # swap is not the best of its subset as the exhaustive search of a dimension is: the
            # swaps go on while one improves, and each improves, so they end.
            kind = -2 - number
            if last_changed == kind:
                return point, value
            updated = True
            while updated:
                point, value, updated = _swap_search(acquisition, point, value, elements, fixed)
                if updated:
                    last_changed = kind
        if last_changed == continuous_kind:
            return point, value
    return point, value


def maximize(acquisition: LogExpectedImprovement, warm_starts: np.ndarray, rng: np.random.Generator,
             n_preliminary_samples: int = 2048, n_local_search: int = 10, tol: float = 1e-4) -> np.ndarray:
    """
    The point that maximizes the acquisition: local searches from the best of
    ``n_preliminary_samples`` points, the warm starts (the best observed points) and others
    drawn by roulette from the preliminary samples, ``n_local_search`` starts in all.
    """
    samples = acquisition.layout.sample(n_preliminary_samples, rng)
    values = acquisition.values(samples)
    best = int(np.argmax(values))
    finite = np.isfinite(values)
    weights = np.where(finite, np.exp(np.where(finite, values - values[best], 0.0)), 0.0)
    weights[best] = 0.0
    total = weights.sum()
    weights = weights / total if total > 0 else weights
    extra = min(n_local_search - len(warm_starts) - 1, int(np.count_nonzero(weights > 0.0)))
    chosen: List[int] = [best]
    if extra > 0:
        chosen += list(rng.choice(len(samples), size=extra, replace=False, p=weights))
    starts = np.vstack([samples[chosen], warm_starts]) if len(warm_starts) else samples[chosen]
    results = [_local_search(acquisition, start, tol) for start in starts]
    point, _ = max(results, key=lambda result: result[1])
    return acquisition.layout.canonical(point[None, :])[0][0]
