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
import warnings
from typing import Optional, Tuple

import numpy as np
from scipy.linalg import cho_solve, solve_triangular
from scipy.optimize import minimize

from metagen.logging.metagen_logger import metagen_logger

# The Gaussian process regressor of Optuna 5.1.0 (optuna/_gp/gp.py and optuna/_gp/prior.py, MIT
# License, Copyright (c) 2018 Preferred Networks, Inc.; its license is in __init__.py),
# written on NumPy and SciPy with the
# gradients by hand where Optuna takes them from PyTorch: a Matérn 5/2 kernel with one length
# scale per dimension, the Hamming distance on categorical dimensions, its parameters fitted by
# maximizing the marginal likelihood plus the same priors, with L-BFGS-B.

#: The least noise variance the fit may reach, as in Optuna.
MINIMUM_NOISE = 1e-6


def matern52(squared_distance: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    The Matérn 5/2 kernel of a squared distance ``d``, ``exp(-s) * (s ** 2 / 3 + s + 1)`` with
    ``s = sqrt(5 d)``, and its derivative with respect to ``d``, ``-5/6 * (1 + s) * exp(-s)``,
    which is finite at zero.
    """
    root = np.sqrt(5.0 * squared_distance)
    exponential = np.exp(-root)
    return exponential * ((5.0 / 3.0) * squared_distance + root + 1.0), (-5.0 / 6.0) * (root + 1.0) * exponential


def _cholesky(covariance: np.ndarray) -> np.ndarray:
    """
    The lower Cholesky factor of a covariance.

    :raises RuntimeError: if the covariance is not finite or not positive definite.
    """
    # The line search of L-BFGS-B tries parameters extreme enough to overflow the covariance to
    # infinity. PyTorch, in Optuna, fails on it as on a matrix that is not positive definite, and
    # the fit falls back to the default parameters; the overflow escaped here as a ValueError of
    # SciPy and ended the run (fn_levy_2, fn_schwefel_2, fn_rosenbrock_30... of the function bench).
    if not np.all(np.isfinite(covariance)):
        raise RuntimeError("The covariance is not finite.")
    try:
        cholesky = np.linalg.cholesky(covariance)
    except np.linalg.LinAlgError as error:
        raise RuntimeError("The covariance is not positive definite.") from error
    if not np.all(np.isfinite(cholesky)):
        raise RuntimeError("The Cholesky factor of the covariance is not finite.")
    return cholesky


def squared_differences(first: np.ndarray, second: np.ndarray, is_categorical: np.ndarray) -> np.ndarray:
    """
    The squared difference on every dimension between every point of ``first`` (n, d) and every
    point of ``second`` (m, d), (n, m, d); 1 or 0 on a categorical dimension, whether they differ.
    """
    differences = first[:, None, :] - second[None, :, :]
    squared = differences * differences
    if is_categorical.any():
        squared[..., is_categorical] = (squared[..., is_categorical] > 0.0).astype(float)
    return squared


class GaussianProcessRegressor:
    """
    A Gaussian process with a Matérn 5/2 kernel over a unit cube, fitted to points ``X`` (n, d)
    and values ``y`` (n,), standardized and to be maximized.

    :param X: The observed points.
    :param y: The observed values.
    :param is_categorical: Which dimensions are categorical.
    :param inverse_squared_lengthscales: One per dimension.
    :param kernel_scale: The variance of the kernel.
    :param noise_var: The variance of the noise.
    """

    def __init__(self, X: np.ndarray, y: np.ndarray, is_categorical: np.ndarray,
                 inverse_squared_lengthscales: np.ndarray, kernel_scale: float, noise_var: float) -> None:
        self.X = X
        self.y = y
        self.is_categorical = is_categorical
        self.inverse_squared_lengthscales = inverse_squared_lengthscales
        self.kernel_scale = kernel_scale
        self.noise_var = noise_var
        self._squared = squared_differences(X, X, is_categorical)
        self._cholesky: Optional[np.ndarray] = None
        self._alpha: Optional[np.ndarray] = None

    @property
    def length_scales(self) -> np.ndarray:
        """The length scale of each dimension, the inverse of the square root of its inverse squared length scale."""
        return 1.0 / np.sqrt(self.inverse_squared_lengthscales)

    def _cache(self) -> None:
        covariance = self.kernel_scale * matern52(self._squared @ self.inverse_squared_lengthscales)[0]
        covariance[np.diag_indices_from(covariance)] += self.noise_var
        self._cholesky = _cholesky(covariance)
        self._alpha = cho_solve((self._cholesky, True), self.y)

    def kernel(self, points: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """The covariance between ``points`` (m, d) and the observed points, (m, n), and its squared differences."""
        squared = squared_differences(points, self.X, self.is_categorical)
        return self.kernel_scale * matern52(squared @ self.inverse_squared_lengthscales)[0], squared

    def posterior(self, points: np.ndarray, gradient_on: Optional[np.ndarray] = None) \
            -> Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]:
        """
        The posterior mean and variance at ``points`` (m, d), and, with ``gradient_on`` (the
        continuous dimensions), their gradients on those dimensions, (m, len(gradient_on)).
        The variance is clipped at zero.
        """
        assert self._cholesky is not None and self._alpha is not None
        squared = squared_differences(points, self.X, self.is_categorical)
        distance = squared @ self.inverse_squared_lengthscales
        value, derivative = matern52(distance)
        covariance = self.kernel_scale * value  # (m, n)
        mean = covariance @ self._alpha
        # V = covariance @ inverse(C), from C = L L^T.
        solved = solve_triangular(self._cholesky, covariance.T, lower=True)  # L^-1 k^T, (n, m)
        variance = self.kernel_scale - np.einsum("nm,nm->m", solved, solved)
        clipped = variance < 0.0
        variance = np.maximum(variance, 0.0)
        if gradient_on is None:
            return mean, variance, None, None
        weighted = solve_triangular(self._cholesky.T, solved, lower=False).T  # k C^-1, (m, n)
        # d k_i / d x_j = scale * matern'(r_i) * 2 * isl_j * (x_j - X_ij), on continuous j.
        differences = points[:, None, gradient_on] - self.X[None, :, gradient_on]  # (m, n, c)
        factor = self.kernel_scale * derivative[..., None] * 2.0 * self.inverse_squared_lengthscales[gradient_on]
        dk = factor * differences  # (m, n, c)
        mean_gradient = np.einsum("mnc,n->mc", dk, self._alpha)
        variance_gradient = -2.0 * np.einsum("mnc,mn->mc", dk, weighted)
        # Where the variance came out below zero from rounding, the clipped variance is flat: its
        # gradient is zero there, as the clamp of PyTorch gives it in Optuna (P-13). Without this
        # the acquisition divided the gradient of the unclipped variance by 2e-12.
        variance_gradient[clipped] = 0.0
        return mean, variance, mean_gradient, variance_gradient

    def _loss(self, raw: np.ndarray, deterministic: bool) -> Tuple[float, np.ndarray]:
        """Minus the marginal log likelihood minus the log prior, and its gradient on the raw parameters."""
        d = self.X.shape[1]
        isl = np.exp(raw[:d])
        scale = float(np.exp(raw[d]))
        noise_part = 0.0 if deterministic else float(np.exp(raw[d + 1]))
        noise = MINIMUM_NOISE + noise_part
        distance = self._squared @ isl
        value, derivative = matern52(distance)
        covariance = scale * value
        covariance[np.diag_indices_from(covariance)] += noise
        cholesky = _cholesky(covariance)
        alpha = cho_solve((cholesky, True), self.y)
        inverse = cho_solve((cholesky, True), np.eye(len(self.y)))
        log_likelihood = -np.log(np.diag(cholesky)).sum() - 0.5 * float(self.y @ alpha)
        # Priors of Optuna: on every isl, -(0.1 / isl + 0.1 * isl); Gamma(2, 1) on the scale
        # and Gamma(1.1, 30) on the noise, without their constants.
        log_prior = (-(0.1 / isl + 0.1 * isl).sum() + (np.log(scale) - scale)
                     + (0.1 * np.log(noise) - 30.0 * noise))
        # d log p / d theta = 0.5 * tr(W dC/dtheta), W = alpha alpha^T - C^-1.
        W = np.outer(alpha, alpha) - inverse
        gradient = np.empty_like(raw)
        weighted = W * (scale * derivative)
        gradient[:d] = 0.5 * isl * np.einsum("ij,ijk->k", weighted, self._squared) + (0.1 / isl - 0.1 * isl)
        gradient[d] = 0.5 * float(np.sum(W * (scale * value))) + (1.0 - scale)
        gradient[d + 1] = 0.0 if deterministic else (0.5 * float(np.trace(W)) + (0.1 / noise - 30.0)) * noise_part
        return -(log_likelihood + log_prior), -gradient

    def fit(self, deterministic: bool = False, gtol: float = 1e-2) -> "GaussianProcessRegressor":
        """
        Fit the kernel parameters from where they are, and cache what the posterior needs.

        :raises RuntimeError: if the optimization fails.
        """
        d = self.X.shape[1]
        start = np.concatenate([np.log(self.inverse_squared_lengthscales),
                                [np.log(self.kernel_scale), np.log(self.noise_var - 0.99 * MINIMUM_NOISE)]])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            result = minimize(self._loss, start, args=(deterministic,), jac=True, method="L-BFGS-B",
                              options={"gtol": gtol})
        if not result.success:
            raise RuntimeError(f"The fit of the kernel parameters failed: {result.message}")
        self.inverse_squared_lengthscales = np.exp(result.x[:d])
        self.kernel_scale = float(np.exp(result.x[d]))
        self.noise_var = MINIMUM_NOISE + (0.0 if deterministic else float(np.exp(result.x[d + 1])))
        self._cache()
        return self


def fit_regressor(X: np.ndarray, y: np.ndarray, is_categorical: np.ndarray,
                  deterministic: bool = False) -> GaussianProcessRegressor:
    """
    A regressor fitted to the points and values, starting from every parameter at one, as
    Optuna does without a cache; if the fit fails, the regressor with those parameters.
    """
    def default() -> GaussianProcessRegressor:
        return GaussianProcessRegressor(X, y, is_categorical, np.ones(X.shape[1]), 1.0, 1.0)

    try:
        return default().fit(deterministic)
    except RuntimeError as error:
        # Optuna says so too, at the level of a warning.
        metagen_logger.warning(f"The fit of the Gaussian process failed ({error}): its default parameters are used.")
        regressor = default()
        regressor._cache()
        return regressor


def standardize(values: np.ndarray) -> np.ndarray:
    """Values to mean 0 and deviation 1, with the infinite ones clipped to the finite extremes first."""
    finite = np.isfinite(values)
    if not finite.all():
        if finite.any():
            values = np.clip(values, values[finite].min(), values[finite].max())
        else:
            values = np.zeros_like(values)
    deviation = values.std()
    # The same floor as Optuna's.
    return (values - values.mean()) / max(deviation, 1e-10)
