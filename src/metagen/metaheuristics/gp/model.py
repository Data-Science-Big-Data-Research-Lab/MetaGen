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
# The Gaussian process of :class:`GaussianProcessSearch`: kernel, fit and posterior.
#
# - Numeric block: Matérn 5/2 with one length scale per coordinate (Rasmussen and Williams, 2006, ch. 4).
# - Categorical block: exponentiated overlap with one length scale per coordinate (Wan et al., 2021, eq. 1), written as
#   ``exp(-(1/d_h) Σ_i mismatch_i / ℓ_i)``, which is 1 between a point and itself.
# - Both blocks: ``(1 − λ)(k_h + k_x)/2 + λ k_h k_x`` (Ru et al., 2020, eq. 2, normalized to 1 on the diagonal), with
#   ``λ = sigmoid(θ)`` learned with the rest.
# - Signal variance fixed at 1 on standardized values (Hvarfner et al., 2024, sec. 5.2); noise learned in
#   ``[1e-6, 0.1]``, fixed at the lower bound for a deterministic objective.
# - Length scales: ``LogNormal(√2 + ln(D)/2, √3)`` (Hvarfner et al., 2024, eq. 4), fitted by maximum a posteriori with
#   L-BFGS-B from the mode of the prior.
# - Values: standardized, then Yeo-Johnson (Yeo and Johnson, 2000; as HEBO, Cowen-Rivers et al., 2022), standardized
#   again.
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
from scipy.linalg import cho_solve, solve_triangular
from scipy.optimize import minimize
from scipy.stats import yeojohnson

from metagen.logging.metagen_logger import metagen_logger

# The lower bound of the noise is that of the measured configuration: TuRBO's 5e-4 kept the fit at
# that bound and the model too smooth on smooth functions of many dimensions
# (metagen-auditoria/mediciones/gp2/INFORME.md, sections 9 and 10).
NOISE_BOUNDS = (1e-6, 0.1)
LENGTH_BOUNDS = (1e-3, 1e3)
LAMBDA_BOUNDS = (-10.0, 10.0)
SQRT5 = math.sqrt(5.0)


# ---------------------------------------------------------------- values

def transform_values(y: np.ndarray) -> np.ndarray:
    """The fitness values the process is fitted to: infinite ones clipped to the worst finite one, standardized,
    Yeo-Johnson, standardized again. Lower is still better."""
    y = np.asarray(y, dtype=float).copy()
    finite = np.isfinite(y)
    if not finite.all():
        y[~finite] = y[finite].max() if finite.any() else 0.0
    y = _standardize(y)
    if np.ptp(y) > 0:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                transformed, _ = yeojohnson(y)
            if np.all(np.isfinite(transformed)):
                y = _standardize(transformed)
        except (ValueError, FloatingPointError, RuntimeError):
            pass
    return y


def _standardize(y: np.ndarray) -> np.ndarray:
    deviation = y.std()
    return (y - y.mean()) / deviation if deviation > 0 else y - y.mean()


# ---------------------------------------------------------------- kernel pieces

def matern52(squared: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Matérn 5/2 of a squared scaled distance ``s``, and its derivative with respect to ``s``."""
    r = np.sqrt(np.maximum(squared, 0.0))
    e = np.exp(-SQRT5 * r)
    value = (1.0 + SQRT5 * r + (5.0 / 3.0) * squared) * e
    derivative = -(5.0 / 6.0) * (1.0 + SQRT5 * r) * e
    return value, derivative


def _squared_distances(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    squared = (a * a).sum(1)[:, None] + (b * b).sum(1)[None, :] - 2.0 * a @ b.T
    return np.maximum(squared, 0.0)


def one_hot(xc: np.ndarray, cardinalities: np.ndarray) -> np.ndarray:
    """The one-hot matrix (m, Σ cardinalities) of categorical codes (m, d_h)."""
    offsets = np.concatenate([[0], np.cumsum(cardinalities)[:-1]])
    result = np.zeros((xc.shape[0], int(cardinalities.sum())))
    if xc.size:
        rows = np.repeat(np.arange(xc.shape[0]), xc.shape[1])
        result[rows, (xc + offsets[None, :]).ravel()] = 1.0
    return result


@dataclass
class Hyperparameters:
    numeric_lengths: np.ndarray
    categorical_lengths: np.ndarray
    lam: float = 0.5
    noise: float = NOISE_BOUNDS[0]


@dataclass
class _Kernel:
    """The kernel between two sets of points, with what its gradients need."""
    value: np.ndarray
    k_x: Optional[np.ndarray]
    dk_x: Optional[np.ndarray]   # derivative of k_x with respect to the squared scaled distance
    k_h: Optional[np.ndarray]
    mismatch_w: Optional[np.ndarray]  # Σ_i mismatch_i / ℓ_i, before the 1/d_h


def kernel(an: np.ndarray, ah_onehot: np.ndarray, bn: np.ndarray, bh_onehot: np.ndarray,
           h: Hyperparameters, cardinalities: np.ndarray) -> _Kernel:
    """The kernel between points A and B, given by their numeric coordinates and the one-hot of their codes."""
    d_x, d_h = an.shape[1], len(cardinalities)
    k_x = dk_x = k_h = mismatch_w = None
    if d_x:
        squared = _squared_distances(an / h.numeric_lengths, bn / h.numeric_lengths)
        k_x, dk_x = matern52(squared)
    if d_h:
        weights = np.repeat(1.0 / h.categorical_lengths, cardinalities)
        match_w = (ah_onehot * weights) @ bh_onehot.T
        mismatch_w = (1.0 / h.categorical_lengths).sum() - match_w
        k_h = np.exp(-mismatch_w / d_h)
    if k_x is not None and k_h is not None:
        value = (1.0 - h.lam) * (k_h + k_x) / 2.0 + h.lam * k_h * k_x
    else:
        value = k_x if k_x is not None else k_h
    assert value is not None
    return _Kernel(value, k_x, dk_x, k_h, mismatch_w)


# ---------------------------------------------------------------- the process

@dataclass
class GaussianProcess:
    """A process fitted to points (numeric ``xn``, codes ``xc``) and transformed values ``y`` (lower is better)."""
    xn: np.ndarray
    xc: np.ndarray
    y: np.ndarray
    cardinalities: np.ndarray
    h: Hyperparameters
    cholesky: np.ndarray = field(init=False)
    alpha: np.ndarray = field(init=False)
    onehot: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        self.onehot = one_hot(self.xc, self.cardinalities)
        covariance = kernel(self.xn, self.onehot, self.xn, self.onehot, self.h, self.cardinalities).value
        covariance[np.diag_indices_from(covariance)] += self.h.noise
        self.cholesky = np.linalg.cholesky(covariance)
        self.alpha = cho_solve((self.cholesky, True), self.y)

    def posterior(self, xn: np.ndarray, xc: np.ndarray, gradient: bool = False, active: Optional[np.ndarray] = None) \
            -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]:
        """Mean and variance at points (m), and with ``gradient`` their gradients on the numeric coordinates (m, d_x),
        zero where ``active`` (m, d_x) is False."""
        onehot = one_hot(xc, self.cardinalities)
        k = kernel(xn, onehot, self.xn, self.onehot, self.h, self.cardinalities)
        mean = k.value @ self.alpha
        solved = solve_triangular(self.cholesky, k.value.T, lower=True)
        variance = np.maximum(1.0 - (solved * solved).sum(0), 0.0)
        if not gradient or xn.shape[1] == 0:
            return mean, variance, None, None
        assert k.k_x is not None and k.dk_x is not None
        mixing = self._mixing_x(k)
        factor = mixing * k.dk_x  # d k / d squared distance, (m, n)
        scale = 2.0 / self.h.numeric_lengths ** 2
        weighted_mean = factor * self.alpha[None, :]
        mean_gradient = scale * (weighted_mean.sum(1)[:, None] * xn - weighted_mean @ self.xn)
        beta = solve_triangular(self.cholesky.T, solved, lower=False).T  # k K^-1, (m, n)
        weighted_var = factor * beta
        variance_gradient = -2.0 * scale * (weighted_var.sum(1)[:, None] * xn - weighted_var @ self.xn)
        variance_gradient[variance <= 0.0] = 0.0
        if active is not None:
            mean_gradient = np.where(active, mean_gradient, 0.0)
            variance_gradient = np.where(active, variance_gradient, 0.0)
        return mean, variance, mean_gradient, variance_gradient

    def _mixing_x(self, k: _Kernel) -> np.ndarray:
        """d k / d k_x."""
        if k.k_h is None:
            return np.ones_like(k.k_x)
        return (1.0 - self.h.lam) / 2.0 + self.h.lam * k.k_h


# ---------------------------------------------------------------- the fit

class _Objective:
    """Minus the log marginal likelihood minus the log prior, and its gradient, on the free parameters."""

    def __init__(self, xn: np.ndarray, xc: np.ndarray, y: np.ndarray, cardinalities: np.ndarray,
                 deterministic: bool) -> None:
        self.xn, self.xc, self.y = xn, xc, y
        self.cardinalities = cardinalities
        self.onehot = one_hot(xc, cardinalities)
        self.d_x, self.d_h = xn.shape[1], len(cardinalities)
        self.deterministic = deterministic
        dimensions = self.d_x + self.d_h
        self.mu = math.sqrt(2.0) + math.log(dimensions) / 2.0
        self.sigma = math.sqrt(3.0)
        # Layout of the free parameters: log ℓ_x, log ℓ_h, [θ_λ], [log noise].
        self.n_lengths = self.d_x + self.d_h
        self.i_lambda = self.n_lengths if (self.d_x > 0 and self.d_h > 0) else None
        index = self.n_lengths + (1 if self.i_lambda is not None else 0)
        self.i_noise = None if deterministic else index
        self.size = index + (0 if deterministic else 1)
        # Pairwise squared numeric differences are not stored: the gradient uses matrix products instead.

    def bounds(self) -> List[Tuple[float, float]]:
        log_l = (math.log(LENGTH_BOUNDS[0]), math.log(LENGTH_BOUNDS[1]))
        result = [log_l] * self.n_lengths
        if self.i_lambda is not None:
            result.append(LAMBDA_BOUNDS)
        if self.i_noise is not None:
            result.append((math.log(NOISE_BOUNDS[0]), math.log(NOISE_BOUNDS[1])))
        return result

    def hyperparameters(self, theta: np.ndarray) -> Hyperparameters:
        lengths = np.exp(theta[:self.n_lengths])
        return Hyperparameters(
            numeric_lengths=lengths[:self.d_x], categorical_lengths=lengths[self.d_x:],
            lam=float(1.0 / (1.0 + math.exp(-theta[self.i_lambda]))) if self.i_lambda is not None else 0.5,
            noise=float(math.exp(theta[self.i_noise])) if self.i_noise is not None else NOISE_BOUNDS[0])

    def theta_of(self, h: Hyperparameters) -> np.ndarray:
        theta = np.empty(self.size)
        theta[:self.n_lengths] = np.log(np.concatenate([h.numeric_lengths, h.categorical_lengths]))
        if self.i_lambda is not None:
            theta[self.i_lambda] = math.log(h.lam / (1.0 - h.lam))
        if self.i_noise is not None:
            theta[self.i_noise] = math.log(h.noise)
        return theta

    def prior_mode(self) -> float:
        """The mode of the length-scale prior, ``exp(μ − σ²)``, as a log length scale."""
        return self.mu - self.sigma ** 2

    def __call__(self, theta: np.ndarray) -> Tuple[float, np.ndarray]:
        h = self.hyperparameters(theta)
        k = kernel(self.xn, self.onehot, self.xn, self.onehot, h, self.cardinalities)
        covariance = k.value.copy()
        covariance[np.diag_indices_from(covariance)] += h.noise
        try:
            cholesky = np.linalg.cholesky(covariance)
        except np.linalg.LinAlgError:
            return 1e10, np.zeros_like(theta)
        alpha = cho_solve((cholesky, True), self.y)
        inverse = cho_solve((cholesky, True), np.eye(len(self.y)))
        n = len(self.y)
        log_likelihood = -0.5 * float(self.y @ alpha) - np.log(np.diag(cholesky)).sum() - 0.5 * n * math.log(2 * math.pi)
        u = theta[:self.n_lengths]
        log_prior = float((-u - (u - self.mu) ** 2 / (2 * self.sigma ** 2)).sum())
        W = np.outer(alpha, alpha) - inverse  # dL/dθ = ½ tr(W dK/dθ)
        gradient = np.zeros_like(theta)
        if self.d_x:
            mixing = (1.0 - h.lam) / 2.0 + h.lam * k.k_h if k.k_h is not None else 1.0
            assert k.dk_x is not None
            G = W * (mixing * k.dk_x)
        if self.d_x:
            z = self.xn / h.numeric_lengths
            g = G.sum(1)
            # Σ_ab G_ab (z_ai − z_bi)² = 2 Σ_a z_ai² g_a − 2 Σ_ab G_ab z_ai z_bi; d s / d log ℓ_i = −2 (Δz_i)².
            pair_sum = 2.0 * (z * z * g[:, None]).sum(0) - 2.0 * (z * (G @ z)).sum(0)
            gradient[:self.d_x] = 0.5 * (-2.0) * pair_sum
        if self.d_h:
            mixing = (1.0 - h.lam) / 2.0 + h.lam * k.k_x if k.k_x is not None else 1.0
            assert k.k_h is not None
            H = W * (mixing * k.k_h)
            # d k_h / d log ℓ_i = k_h · mismatch_i / (ℓ_i d_h); Σ_ab H_ab mismatch_abi = Σ H − Σ_ab H_ab match_abi.
            matched = ((H @ self.onehot) * self.onehot).sum(0)
            offsets = np.concatenate([[0], np.cumsum(self.cardinalities)[:-1]])
            matched_per = np.add.reduceat(matched, offsets) if matched.size else np.zeros(self.d_h)
            mismatched = H.sum() - matched_per
            gradient[self.d_x:self.n_lengths] = 0.5 * mismatched / (h.categorical_lengths * self.d_h)
        if self.i_lambda is not None:
            assert k.k_x is not None and k.k_h is not None
            dk = -(k.k_h + k.k_x) / 2.0 + k.k_h * k.k_x
            gradient[self.i_lambda] = 0.5 * float((W * dk).sum()) * h.lam * (1.0 - h.lam)
        if self.i_noise is not None:
            gradient[self.i_noise] = 0.5 * float(np.trace(W)) * h.noise
        gradient[:self.n_lengths] += -1.0 - (u - self.mu) / self.sigma ** 2
        return -(log_likelihood + log_prior), -gradient


def fit(xn: np.ndarray, xc: np.ndarray, y: np.ndarray, cardinalities: np.ndarray,
        deterministic: bool) -> GaussianProcess:
    """
    The process fitted to points by maximum a posteriori, with L-BFGS-B from the mode of the prior of the length
    scales. If the fit fails, a warning is logged and the process keeps its starting parameters.

    :param xn: The numeric coordinates of the points, (n, d_x).
    :type xn: numpy.ndarray
    :param xc: The categorical codes of the points, (n, d_h).
    :type xc: numpy.ndarray
    :param y: The transformed values of the points; lower is better.
    :type y: numpy.ndarray
    :param cardinalities: The number of codes of every categorical coordinate, "absent" included.
    :type cardinalities: numpy.ndarray
    :param deterministic: Whether the values have no noise: the noise is then fixed at its lower bound.
    :type deterministic: bool
    :return: The fitted process.
    :rtype: GaussianProcess
    """
    objective = _Objective(xn, xc, y, cardinalities, deterministic)
    bounds = objective.bounds()
    lows = np.array([b[0] for b in bounds])
    highs = np.array([b[1] for b in bounds])
    start = np.empty(objective.size)
    start[:objective.n_lengths] = objective.prior_mode()
    if objective.i_lambda is not None:
        start[objective.i_lambda] = 0.0
    if objective.i_noise is not None:
        start[objective.i_noise] = 0.5 * (math.log(NOISE_BOUNDS[0]) + math.log(NOISE_BOUNDS[1]))
    start = np.clip(start, lows, highs)
    theta = start
    # A failed fit used to go unnoticed (P-14): it is logged, as the previous implementation did.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            result = minimize(objective, start, jac=True, method="L-BFGS-B", bounds=bounds)
        if np.isfinite(result.fun):
            theta = result.x
        else:
            metagen_logger.warning("The fit of the Gaussian process gave no finite value: its starting parameters "
                                   "are used.")
    except (ValueError, ArithmeticError, np.linalg.LinAlgError, RuntimeError) as error:
        metagen_logger.warning(f"The fit of the Gaussian process failed ({error}): its starting parameters are used.")
    return GaussianProcess(xn, xc, y, cardinalities, objective.hyperparameters(theta))
