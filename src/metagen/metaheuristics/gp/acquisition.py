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
# The acquisition of :class:`GaussianProcessSearch` and its optimization: the logarithm of the expected improvement
# (Ament et al., 2023), the trust region (Eriksson et al., 2019; Wan et al., 2021) and the interleaved local search
# (Wan et al., 2021, sec. 3.2).
from __future__ import annotations

import math
import sys
import warnings
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import minimize
from scipy.special import erfcx, log_ndtr, ndtr
from scipy.stats import qmc

from metagen.metaheuristics.gp.encoding import CategoricalMove, Layout
from metagen.metaheuristics.gp.model import GaussianProcess

_C1 = 0.5 * math.log(2.0 * math.pi)
_C2 = 0.5 * math.log(math.pi / 2.0)
# The machine epsilon of a float from the standard library, not from NumPy: the documentation imports this module with
# NumPy mocked.
_TINY_Z = -1.0 / math.sqrt(sys.float_info.epsilon)


# ---------------------------------------------------------------- logEI

def _log1mexp(x: np.ndarray) -> np.ndarray:
    """log(1 − exp(x)) for x < 0, accurate on both sides of −ln 2."""
    return np.where(x > -math.log(2.0), np.log(-np.expm1(x)), np.log1p(-np.exp(x)))


def log_h(z: np.ndarray) -> np.ndarray:
    """log(φ(z) + z Φ(z)), by the three branches of Ament et al. (2023, eq. 9)."""
    z = np.asarray(z, dtype=float)
    out = np.empty_like(z)
    upper = z > -1.0
    zu = z[upper]
    out[upper] = np.log(np.exp(-0.5 * zu * zu - _C1) + zu * ndtr(zu))
    middle = (~upper) & (z > _TINY_Z)
    zm = z[middle]
    out[middle] = -0.5 * zm * zm - _C1 + _log1mexp(np.log(erfcx(-zm / math.sqrt(2.0)) * np.abs(zm)) + _C2)
    lower = z <= _TINY_Z
    zl = z[lower]
    out[lower] = -0.5 * zl * zl - _C1 - 2.0 * np.log(np.abs(zl))
    return out


def log_ei(model: GaussianProcess, best: float, xn: np.ndarray, xc: np.ndarray, gradient: bool = False,
           active: Optional[np.ndarray] = None) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """logEI below ``best`` (the process models values to minimize) at points, and its gradient on the numeric
    coordinates. Where the variance is zero the value is −inf and the gradient zero."""
    mean, variance, mean_gradient, variance_gradient = model.posterior(xn, xc, gradient=gradient, active=active)
    sd = np.sqrt(variance)
    positive = sd > 1e-12
    value = np.full(mean.shape, -np.inf)
    z = np.zeros_like(mean)
    z[positive] = (best - mean[positive]) / sd[positive]
    lh = np.zeros_like(mean)
    lh[positive] = log_h(z[positive])
    value[positive] = np.log(sd[positive]) + lh[positive]
    if not gradient or mean_gradient is None or variance_gradient is None:
        return value, None
    # d log h / d z = Φ(z) / h(z); z = (best − μ) / σ; σ' = var' / (2σ).
    ratio = np.zeros_like(mean)
    ratio[positive] = np.exp(log_ndtr(z[positive]) - lh[positive])
    safe_sd = np.where(positive, sd, 1.0)
    sd_gradient = variance_gradient / (2.0 * safe_sd[:, None])
    grad = sd_gradient / safe_sd[:, None] + ratio[:, None] * (-mean_gradient - z[:, None] * sd_gradient) / safe_sd[:, None]
    grad[~positive] = 0.0
    return value, grad


# ---------------------------------------------------------------- trust region

L_INIT, L_MIN, L_MAX = 0.8, 2.0 ** -7, 1.6
TAU_SUCCESS = 3


@dataclass
class Region:
    """The state of the trust region at an iteration, deduced from the history."""
    length: float
    center: int          # index in the history of the local best (the best since the last restart)
    restart: bool        # this iteration proposes over the whole domain
    restarts: int


def replay_region(fitness: Sequence[float], start: int, dimensions: int) -> Region:
    """The trust region after the evaluations ``fitness`` (in order), the first ``start`` of which are the initial
    design. Successes and failures as in TuRBO (Eriksson et al., 2019, sec. 2 and app. D), counted per evaluation:
    ``τ_succ = 3``, ``τ_fail = D``; on a restart the next proposal is global and the region starts again around what
    it finds."""
    # TuRBO counts per batch of q proposals, with τ_fail = ⌈D/q⌉ failed batches. The history is a flat list that does
    # not keep where a batch of the global distribution model starts and ends, so the count goes per evaluation: D
    # evaluations without improvement are about ⌈D/q⌉ failed batches of q (decision of 9 Dec 2026,
    # metagen-auditoria/mediciones/gp2/SPEC.md, section 4.8).
    tau_fail = max(1, dimensions)
    values = [v if math.isfinite(v) else math.inf for v in fitness]
    center = int(np.argmin(values[:start])) if start > 0 else 0
    length, successes, failures, restarts = L_INIT, 0, 0, 0
    pending_restart = False
    for i in range(start, len(values)):
        if pending_restart:
            # The global proposal opens a new local run: the region is centred on it.
            pending_restart = False
            center, length, successes, failures = i, L_INIT, 0, 0
            continue
        if values[i] < values[center]:
            center = i
            successes, failures = successes + 1, 0
        else:
            successes, failures = 0, failures + 1
        if successes >= TAU_SUCCESS:
            length, successes = min(2.0 * length, L_MAX), 0
        elif failures >= tau_fail:
            length, failures = length / 2.0, 0
            if length < L_MIN:
                pending_restart = True
                restarts += 1
    return Region(length=length, center=center, restart=pending_restart, restarts=restarts)


def region_bounds(center: np.ndarray, length: float, numeric_lengths: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """The box of the region on the numeric block: side ``ℓ_i L / (Π ℓ_j)^(1/d)`` around the centre, in the cube."""
    if center.size == 0:
        return center.copy(), center.copy()
    weights = numeric_lengths / math.exp(np.log(numeric_lengths).mean())
    half = weights * length / 2.0
    return np.clip(center - half, 0.0, 1.0), np.clip(center + half, 0.0, 1.0)


def hamming_radius(length: float, d_h: int) -> int:
    """The radius of the region on the categorical block, ``round(d_h L)`` within ``[1, d_h]``."""
    return int(min(max(round(d_h * length), 1), d_h)) if d_h else 0


# ---------------------------------------------------------------- optimization

@dataclass
class SearchOptions:
    """How hard the acquisition is optimized."""
    n_candidates: int = 2048     # points scored before the local searches
    n_local_search: int = 10     # local searches, from the best of them
    max_steps: int = 100         # steps of a local search at most
    numeric_iterations: int = 20  # iterations of L-BFGS-B in a numeric step


class Proposer:
    """Finds the point that maximizes logEI within the region."""

    def __init__(self, layout: Layout, model: GaussianProcess, best_value: float, center: Tuple[np.ndarray, np.ndarray],
                 length: Optional[float], options: SearchOptions, rng: np.random.Generator) -> None:
        self.layout = layout
        self.model = model
        self.best_value = best_value
        self.center_n, self.center_c = center
        self.options = options
        self.rng = rng
        d_x, d_h = layout.d_x, layout.d_h
        if length is None:  # no region: the whole domain
            self.low, self.high = np.zeros(d_x), np.ones(d_x)
            self.radius = d_h
        else:
            self.low, self.high = region_bounds(self.center_n, length, model.h.numeric_lengths)
            self.radius = hamming_radius(length, d_h)

    # -------------------------------------------------- candidates

    def _perturb_categorical(self, count: int) -> np.ndarray:
        """Codes within the Hamming ball: each categorical variable changes with probability min(1, 20/d), at most
        ``radius`` coordinates in all."""
        codes = np.repeat(self.center_c[None, :], count, axis=0)
        moves = self.layout.moves
        if not moves:
            return codes
        probability = min(1.0, 20.0 / len(moves))
        for row in range(count):
            budget = self.radius
            chosen = np.nonzero(self.rng.random(len(moves)) < probability)[0]
            self.rng.shuffle(chosen)
            for index in chosen:
                if budget <= 0:
                    break
                budget -= self._apply_move(codes[row], moves[index], budget)
        return codes

    def _apply_move(self, codes: np.ndarray, move: CategoricalMove, budget: int) -> int:
        """Change one categorical variable or subset of ``codes`` in place; the Hamming distance it adds."""
        if move.kind == "cat":
            slot = move.slots[0]
            if move.categories < 2:
                return 0
            current = codes[slot]
            if current >= move.categories:  # inactive: any category (canonical() puts "absent" back if it stays so)
                codes[slot] = self.rng.integers(0, move.categories)
                return 1
            choice = self.rng.integers(0, move.categories - 1)
            codes[slot] = choice if choice < current else choice + 1
            return 1
        bits = codes[move.slots]
        if bits[0] > 1:  # inactive subset
            return 0
        on, off = np.nonzero(bits == 1)[0], np.nonzero(bits == 0)[0]
        size = on.size
        options = []
        if on.size and off.size and budget >= 2:
            options.append("swap")
        if size < move.max_size and off.size:
            options.append("add")
        if size > move.min_size and on.size:
            options.append("remove")
        if not options:
            return 0
        kind = options[self.rng.integers(len(options))]
        if kind == "swap":
            bits[self.rng.choice(on)], bits[self.rng.choice(off)] = 0, 1
            changed = 2
        elif kind == "add":
            bits[self.rng.choice(off)] = 1
            changed = 1
        else:
            bits[self.rng.choice(on)] = 0
            changed = 1
        codes[move.slots] = bits
        return changed

    def candidates(self) -> Tuple[np.ndarray, np.ndarray]:
        """Half from a scrambled Sobol sequence over the box, each coordinate moved with probability min(1, 20/d)
        (Eriksson et al., 2019, app. D); half Gaussian around the centre with the side of the box as deviation."""
        total = self.options.n_candidates
        d_x = self.layout.d_x
        sobol_count = total // 2
        gauss_count = total - sobol_count
        parts_n, parts_c = [], []
        if d_x:
            seed = int(self.rng.integers(0, 2 ** 31 - 1))
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                unit = qmc.Sobol(d_x, scramble=True, seed=seed).random(sobol_count)
            points = self.low + unit * (self.high - self.low)
            keep = self.rng.random((sobol_count, d_x)) >= min(1.0, 20.0 / d_x)
            points[keep] = np.broadcast_to(self.center_n, points.shape)[keep]
            side = self.high - self.low
            gauss = self.center_n + self.rng.normal(size=(gauss_count, d_x)) * side
            gauss = np.clip(gauss, self.low, self.high)
            parts_n = [points, gauss]
        else:
            parts_n = [np.zeros((sobol_count, 0)), np.zeros((gauss_count, 0))]
        parts_c = [self._perturb_categorical(sobol_count), self._perturb_categorical(gauss_count)]
        xn = np.vstack(parts_n)
        xc = np.vstack(parts_c)
        return self.layout.canonical(xn, xc, self.rng)

    # -------------------------------------------------- local search

    def _score(self, xn: np.ndarray, xc: np.ndarray) -> np.ndarray:
        return log_ei(self.model, self.best_value, xn, xc)[0]

    def _numeric_step(self, xn: np.ndarray, xc: np.ndarray, value: float) -> Tuple[np.ndarray, np.ndarray, float]:
        """A few iterations of L-BFGS-B on the active numeric coordinates within the box, then the grid."""
        active_n, _ = self.layout.active(xn[None, :], xc[None, :])
        free = np.nonzero(active_n[0])[0]
        if free.size == 0:
            return xn, xc, value
        lows, highs = self.low[free], self.high[free]
        start = np.clip(xn[free], lows, highs)
        mask = np.zeros((1, self.layout.d_x), dtype=bool)
        mask[0, free] = True

        def negative(sub: np.ndarray) -> Tuple[float, np.ndarray]:
            point = xn.copy()
            point[free] = sub
            v, g = log_ei(self.model, self.best_value, point[None, :], xc[None, :], gradient=True, active=mask)
            assert g is not None
            if not np.isfinite(v[0]):
                return 1e300, np.zeros_like(sub)
            return -float(v[0]), -g[0, free]

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            result = minimize(negative, start, jac=True, method="L-BFGS-B", bounds=list(zip(lows, highs)),
                              options={"maxiter": self.options.numeric_iterations})
        moved = xn.copy()
        moved[free] = result.x
        cn, cc = self.layout.canonical(moved[None, :], xc[None, :], self.rng)
        new_value = float(self._score(cn, cc)[0])
        if new_value > value:
            return cn[0], cc[0], new_value
        return xn, xc, value

    def _categorical_step(self, xn: np.ndarray, xc: np.ndarray, value: float) -> Tuple[np.ndarray, np.ndarray, float]:
        """One random neighbour at Hamming distance 1 (a swap, addition or removal in a subset) within the ball,
        accepted if it improves (Wan et al., 2021, sec. 3.1)."""
        moves = self.layout.moves
        if not moves:
            return xn, xc, value
        for _ in range(3):  # a few tries to find a move that keeps the point in the ball
            move = moves[self.rng.integers(len(moves))]
            codes = xc.copy()
            if self._apply_move(codes, move, 2) == 0:
                continue
            cn, cc = self.layout.canonical(xn[None, :], codes[None, :], self.rng)
            if int((cc[0] != self.center_c).sum()) > self.radius:
                continue
            new_value = float(self._score(cn, cc)[0])
            if new_value > value:
                return cn[0], cc[0], new_value
            return xn, xc, value
        return xn, xc, value

    def local_search(self, xn: np.ndarray, xc: np.ndarray, value: float) -> Tuple[np.ndarray, np.ndarray, float]:
        """Interleaved steps (Wan et al., 2021, sec. 3.2). The numeric step runs again only after the categorical part
        changed: with the same categories it would start from where the last one stopped (decision ours: it was most
        of the cost of a proposal on small domains)."""
        stale = 0
        numeric_pending = True
        for _ in range(self.options.max_steps):
            before = value
            codes = xc
            xn, xc, value = self._categorical_step(xn, xc, value)
            if xc is not codes:
                numeric_pending = True
            if numeric_pending:
                xn, xc, value = self._numeric_step(xn, xc, value)
                numeric_pending = False
            stale = stale + 1 if value <= before else 0
            if stale >= 3:  # neither step improved three times in a row
                break
        return xn, xc, value

    def propose(self, evaluated: set) -> Tuple[np.ndarray, np.ndarray]:
        """The best point found that is not one of the ``evaluated`` keys."""
        xn, xc = self.candidates()
        xn = np.vstack([xn, self.center_n[None, :]])
        xc = np.vstack([xc, self.center_c[None, :]])
        scores = self._score(xn, xc)
        order = np.argsort(-scores, kind="stable")
        found: List[Tuple[float, np.ndarray, np.ndarray]] = []
        seen = set()
        for index in order:
            key = Layout.key(xn[index], xc[index])
            if key in seen:
                continue
            seen.add(key)
            found.append((float(scores[index]), xn[index], xc[index]))
            if len(found) >= self.options.n_local_search:
                break
        results = [self.local_search(n.copy(), c.copy(), s) for s, n, c in found]
        results += [(n, c, s) for s, n, c in found]
        for index in order[:64]:
            results.append((xn[index], xc[index], float(scores[index])))
        results.sort(key=lambda item: -item[2])
        for n, c, _ in results:
            if self.layout.has_permutations or Layout.key(n, c) not in evaluated:
                return n, c
        # Every candidate was evaluated already: a random point of the box.
        point = self.low + self.rng.random(self.layout.d_x) * (self.high - self.low)
        rn, rc = self.layout.canonical(point[None, :], self._perturb_categorical(1), self.rng)
        return rn[0], rc[0]
