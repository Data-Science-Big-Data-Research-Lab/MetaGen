"""
GaussianProcessSearch: the unit cube a domain becomes, the regressor and its gradients, and what the
search proposes on conditional variables, subsets, permutations and logarithmic scales.
"""
import math
import sys

import numpy as np
import pytest
from scipy.optimize import approx_fprime

from conftest import build_full_domain
from metagen.framework import Domain
from metagen.framework.rng import get_numpy_rng, set_seed
from metagen.metaheuristics import GaussianProcessSearch
from metagen.metaheuristics.gp.acquisition import LogExpectedImprovement, standard_log_ei
from metagen.metaheuristics.gp.encoding import NEUTRAL_NUMERIC, Layout
from metagen.metaheuristics.gp.regressor import GaussianProcessRegressor, _cholesky, fit_regressor, standardize
from metagen.metaheuristics.tools import solution_class


def _conditional_domain() -> Domain:
    domain = Domain()
    domain.define_categorical("solver", ["sgd", "adam"])
    domain.define_real("momentum", 0.0, 0.99)
    domain.set_condition("momentum", "solver", ["sgd"])
    domain.define_real("lr", 1e-5, 1e-1, log=True)
    domain.define_integer("units", 4, 512, log=True)
    domain.define_subset("features", list("abcdef"), min_size=2, max_size=4)
    domain.define_permutation("order", [1, 2, 3, 4])
    return domain


@pytest.mark.parametrize("build", [build_full_domain, _conditional_domain], ids=["full", "conditional"])
def test_a_point_of_the_cube_is_the_point_of_the_solution_it_decodes_to(build):
    domain = build()
    set_seed(0)
    layout = Layout(domain)
    solution_type = solution_class(domain)
    for point in layout.sample(64, get_numpy_rng()):
        solution = layout.decode(point, solution_type(domain, connector=domain.get_connector()))
        assert np.allclose(layout.encode(solution), point)


@pytest.mark.parametrize("build", [build_full_domain, _conditional_domain], ids=["full", "conditional"])
def test_which_dimensions_are_active_is_what_decoding_each_point_gives(build):
    # active() decodes the dimensions a requirement reads with NumPy, once per point set; this is
    # the slow and plain reading it replaced, a point and a dimension at a time.
    domain = build()
    set_seed(1)
    layout = Layout(domain)
    points = layout.sample(32, get_numpy_rng())
    expected = np.ones(points.shape, dtype=bool)
    for index, slot in enumerate(layout.slots):
        for kind, source, value in slot.requires:
            taken = [layout.slots[source].value(coordinate) for coordinate in points[:, source]]
            if kind == "condition":
                expected[:, index] &= np.array([t in value for t in taken])
            else:
                expected[:, index] &= expected[:, source] & (np.array(taken) > value)
    assert (layout.active(points) == expected).all()


def test_a_variable_out_of_its_condition_holds_the_neutral_value():
    domain = _conditional_domain()
    set_seed(2)
    layout = Layout(domain)
    solution_type = solution_class(domain)
    momentum = [slot.path for slot in layout.slots].index(("momentum",))
    for _ in range(30):
        solution = solution_type(domain, connector=domain.get_connector())
        point = layout.encode(solution)
        if solution["solver"] == "adam":
            assert point[momentum] == NEUTRAL_NUMERIC
        else:
            assert point[momentum] == pytest.approx(layout.slots[momentum].coordinate(solution["momentum"]))


def _data(seed: int = 1):
    rng = np.random.default_rng(seed)
    X = rng.random((30, 4))
    X[:, 3] = rng.integers(0, 3, 30)
    y = standardize(-(np.sin(6 * X[:, 0]) + X[:, 1] ** 2 + 0.3 * X[:, 3] + rng.normal(0, 0.05, 30)))
    return X, y, np.array([False, False, False, True])


@pytest.mark.parametrize("deterministic", [False, True])
def test_the_gradient_of_the_likelihood_is_that_of_finite_differences(deterministic):
    X, y, categorical = _data()
    regressor = GaussianProcessRegressor(X, y, categorical, np.ones(4), 1.0, 1.0)
    raw = np.random.default_rng(3).normal(0.0, 0.5, 6)
    _, gradient = regressor._loss(raw, deterministic)
    numeric = approx_fprime(raw, lambda r: regressor._loss(r, deterministic)[0], 1e-6)
    assert np.allclose(gradient, numeric, rtol=1e-4, atol=1e-5)


def test_the_gradients_of_the_posterior_and_the_acquisition_are_those_of_finite_differences():
    domain = Domain()
    domain.define_real("a", 0.0, 1.0)
    domain.define_real("b", -2.0, 2.0)
    domain.define_integer("k", 0, 30)
    domain.define_categorical("c", ["x", "y", "z"])
    layout = Layout(domain)
    rng = np.random.default_rng(0)
    X = layout.sample(30, rng)
    y = standardize(-(X[:, 0] - 0.3) ** 2 - (X[:, 1] - 0.6) ** 2 - 0.1 * X[:, 3])
    regressor = fit_regressor(X, y, layout.is_categorical)
    points = layout.sample(8, rng)
    continuous = layout.continuous
    mean, variance, mean_gradient, variance_gradient = regressor.posterior(points, continuous)
    acquisition = LogExpectedImprovement(regressor, layout, float(y.max()))
    values, gradients = acquisition.values_and_gradients(points, continuous)
    step = 1e-6
    for column, dimension in enumerate(continuous):
        moved = points.copy()
        moved[:, dimension] += step
        moved_mean, moved_variance, _, _ = regressor.posterior(moved)
        assert np.allclose((moved_mean - mean) / step, mean_gradient[:, column], rtol=1e-3, atol=1e-4)
        assert np.allclose((moved_variance - variance) / step, variance_gradient[:, column], rtol=1e-3, atol=1e-4)
        numeric = (acquisition.values(moved) - values) / step
        assert np.allclose(numeric, gradients[:, column], rtol=1e-3, atol=1e-3 * np.abs(gradients[:, column]).max())


def test_the_logarithm_of_the_expected_improvement_is_stable_far_below_the_best():
    values, derivatives = standard_log_ei(np.array([-40.0, -26.0, -25.0, -1.0, 0.0, 3.0]))
    assert np.isfinite(values).all() and np.isfinite(derivatives).all()
    assert (np.diff(values) > 0).all()


def test_a_covariance_that_overflows_fails_the_fit_and_does_not_end_the_run():
    # The line search of L-BFGS-B tries parameters that overflow the covariance to infinity: that
    # escaped as a ValueError of SciPy and ended runs of the function bench; it is a failed fit,
    # which falls back to the default parameters, as in Optuna.
    X, y, categorical = _data()
    regressor = GaussianProcessRegressor(X, y, categorical, np.ones(4), 1.0, 1.0)
    with np.errstate(all="ignore"), pytest.raises(RuntimeError):
        regressor._loss(np.full(6, 800.0), False)
    with pytest.raises(RuntimeError):
        _cholesky(np.full((3, 3), np.inf))


def test_conditional_variables_subsets_and_permutations_stay_valid_and_the_search_finds_the_optimum():
    domain = _conditional_domain()
    seen = []

    def fitness(solution):
        seen.append(solution)
        value = abs(math.log10(solution["lr"]) + 3) + abs(math.log2(solution["units"]) - 6) / 6
        value += len(solution["features"]) * 0.1
        value += 0 if solution["solver"] == "adam" else 1 - solution["momentum"]
        return value

    search = GaussianProcessSearch(domain, fitness, max_evaluations=40, seed=1)
    best = search.run()
    core = domain.get_core()
    for solution in seen:
        assert 2 <= len(solution["features"]) <= 4
        assert sorted(solution["order"]) == [1, 2, 3, 4]
        assert 1e-5 <= solution["lr"] <= 1e-1 and 4 <= solution["units"] <= 512
        assert core.check("features", list(solution["features"]))
    assert best.get_fitness() < 0.6


def test_it_runs_the_same_without_threadpoolctl(monkeypatch):
    domain = Domain()
    domain.define_real("x", -5.0, 5.0)
    domain.define_real("y", -5.0, 5.0)

    def fitness(solution):
        return solution["x"] ** 2 + solution["y"] ** 2

    monkeypatch.setitem(sys.modules, "threadpoolctl", None)
    best = GaussianProcessSearch(domain, fitness, max_evaluations=25, seed=0).run()
    assert best.get_fitness() < 1.0


@pytest.mark.parametrize("define", [
    lambda domain: domain.define_integer("k", 1, 6, step=2),
    lambda domain: domain.define_integer("k", 0, 10, step=4),
    lambda domain: domain.define_real("k", 0.0, 1.0, step=0.3),
], ids=["integer 1..6 step 2", "integer 0..10 step 4", "real 0..1 step 0.3"])
def test_a_step_that_does_not_divide_the_range_proposes_values_on_the_grid(define):
    # The upper end of the cube was the bound of the definition, off the grid when the step does
    # not divide the range: an integer in [1, 6] with step 2 was proposed as 6 and the domain
    # refused it, on every seed.
    domain = Domain()
    define(domain)
    seen = []
    for seed in range(4):
        GaussianProcessSearch(domain, lambda solution: seen.append(solution["k"]) or (solution["k"] - 0.6) ** 2,
                              max_evaluations=20, seed=seed).run()
    core = domain.get_core()
    assert all(core.check("k", value) for value in seen)


def test_a_dynamic_structure_whose_length_step_does_not_divide_its_range_gets_allowed_lengths():
    domain = Domain()
    domain.define_dynamic_structure("v", 1, 6, 2)
    domain.set_structure_to_real("v", 0.0, 1.0)
    lengths = []

    def fitness(solution):
        lengths.append(len(solution["v"]))
        return len(solution["v"]) + sum(solution["v"])

    for seed in range(4):
        GaussianProcessSearch(domain, fitness, max_evaluations=20, seed=seed).run()
    assert set(lengths) <= {1, 3, 5}


def test_an_integer_with_billions_of_values_is_searched_without_building_its_grid():
    # The grid of every discrete dimension was built whole at every start of the local search:
    # an integer in [0, 2**31 - 1] took the memory and the run never ended.
    domain = Domain()
    domain.define_integer("seed", 0, 2 ** 31 - 1)
    domain.define_real("x", -1.0, 1.0)
    layout = Layout(domain)
    assert layout.slots[0].size == 2 ** 31
    target = 10 ** 9
    best = GaussianProcessSearch(domain, lambda solution: solution["x"] ** 2 + abs(solution["seed"] - target) / target,
                                 max_evaluations=25, seed=0).run()
    assert 0 <= best["seed"] <= 2 ** 31 - 1


def test_the_grid_of_a_discrete_dimension_is_walked_as_if_it_were_built():
    domain = Domain()
    domain.define_integer("units", 4, 512, log=True)
    domain.define_integer("n", 0, 300, step=7)
    for slot in Layout(domain).slots:
        grid = slot.choices()
        assert len(grid) == slot.size and (np.diff(grid) > 0).all()
        for coordinate in np.linspace(-0.05, 1.05, 101):
            assert slot.nearest(coordinate) == int(np.argmin(np.abs(grid - coordinate)))
