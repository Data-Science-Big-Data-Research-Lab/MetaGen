"""
GaussianProcessSearch: the encoding of a domain on every kind of variable, the kernel, the gradients of the fit, the
posterior and the acquisition against finite differences, the logarithm of the expected improvement against its
definition, the trust region on fixed sequences, the batch of the global distribution model, and what the search
proposes on conditional variables, steps, subsets, permutations and dynamic structures.
"""
import logging
import math
import os
from decimal import Decimal, getcontext

import numpy as np
import pytest
from scipy.special import ndtr

from conftest import build_full_domain
from metagen.framework import Domain
from metagen.framework.rng import set_seed
from metagen.metaheuristics import GaussianProcessSearch
from metagen.metaheuristics.gp import model as model_module
from metagen.metaheuristics.gp import gaussian_process_search as search_module
from metagen.metaheuristics.gp.acquisition import (L_INIT, L_MAX, L_MIN, Proposer, SearchOptions, hamming_radius,
                                                   log_ei, log_h, region_bounds, replay_region)
from metagen.metaheuristics.gp.encoding import NEUTRAL, Layout, build_layout
from metagen.metaheuristics.gp.model import (NOISE_BOUNDS, Hyperparameters, _Objective, fit, kernel, one_hot,
                                             transform_values)
from metagen.metaheuristics.tools import solution_class


def _mixed_domain() -> Domain:
    """What the full domain lacks: conditions on a categorical and on an integer, logarithmic scales, steps that do not
    divide the range, subsets of free and fixed size, a permutation and a positional dynamic structure."""
    d = Domain()
    d.define_categorical("kernel", ["rbf", "poly", "sigmoid"])
    d.define_integer("degree", 2, 5)
    d.set_condition("degree", "kernel", ["poly"])
    d.define_integer("depth_mode", 0, 2)
    d.define_real("rate", 1e-4, 1e-1, log=True)
    d.set_condition("rate", "depth_mode", [1, 2])
    d.define_integer("units", 4, 512, log=True)
    d.define_integer("batch", 16, 250, 16)
    d.define_real("frac", 0.1, 1.0, 0.25)
    d.define_subset("features", list(range(8)), 2, 5)
    d.define_subset("fixed", ["a", "b", "c", "d", "e"], 3, 3)
    d.define_permutation("route", [1, 2, 3, 4])
    d.define_dynamic_structure("layers", 1, 3)
    d.define_integer("w0", 8, 64)
    d.define_integer("w1", 8, 128)
    d.define_integer("w2", 8, 256)
    d.set_structure_to_variables("layers", ["w0", "w1", "w2"])
    return d


def _fitness(solution) -> float:
    return float(sum(hash(str(solution[name])) % 97 for name in solution))


@pytest.fixture(params=["full", "mixed"])
def domain(request):
    return build_full_domain() if request.param == "full" else _mixed_domain()


def _random_solutions(domain, count, seed=0):
    set_seed(seed)
    return [solution_class(domain)(domain) for _ in range(count)]


def _close(a, b) -> bool:
    """Equal, with floats compared up to rounding, at any depth."""
    if isinstance(a, float) or isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k]) for k in a)
    return a == b


# ---------------------------------------------------------------- encoding

def test_encode_decode_round_trip(domain):
    """A solution encoded and decoded is the same solution: same point, same active values (a permutation is copied
    from the template when no generator is given)."""
    layout = build_layout(domain)
    for solution in _random_solutions(domain, 30):
        xn, xc = layout.encode(solution)
        decoded = layout.decode(xn, xc, template=solution, rng=None)
        xn2, xc2 = layout.encode(decoded)
        assert Layout.key(xn, xc) == Layout.key(xn2, xc2)
        for name in solution:
            if solution.is_active(name):
                assert _close(decoded[name], solution[name]), name


def test_decoded_points_are_valid_solutions(domain):
    """Any point of the cube and any codes, made canonical, decode to a solution the domain accepts."""
    layout = build_layout(domain)
    rng = np.random.default_rng(1)
    xn = rng.random((40, layout.d_x))
    xc = np.stack([rng.integers(0, leaf.absent + 1, 40) for leaf in layout.categorical], axis=1) \
        if layout.d_h else np.zeros((40, 0), dtype=np.int64)
    xn, xc = layout.canonical(xn, xc, rng)
    template = _random_solutions(domain, 1, seed=3)[0]
    for i in range(40):
        solution = layout.decode(xn[i], xc[i], template=template, rng=rng)
        for name in solution:
            if solution.is_active(name):
                assert domain.get_core().get(name).check_value(solution[name]), (name, solution[name])


def test_inactive_coordinates_take_their_fixed_value():
    domain = _mixed_domain()
    layout = build_layout(domain)
    for solution in _random_solutions(domain, 40, seed=5):
        xn, xc = layout.encode(solution)
        active_n, active_h = layout.active(xn[None, :], xc[None, :])
        assert np.all(xn[~active_n[0]] == NEUTRAL)
        absent = np.array([leaf.absent for leaf in layout.categorical])
        assert np.all(xc[~active_h[0]] == absent[~active_h[0]])
        assert np.all(xc[active_h[0]] < absent[active_h[0]])


def test_steps_stay_on_their_grid():
    layout = build_layout(_mixed_domain())
    batch = next(leaf for leaf in layout.numeric if leaf.step == 16)
    frac = next(leaf for leaf in layout.numeric if leaf.step == 0.25)
    values = batch.decode_array(np.linspace(0, 1, 101))
    assert set(np.unique(values)) <= set(range(16, 251, 16)) and values.max() == 240
    assert frac.decode(1.0) == pytest.approx(0.85) and frac.decode(0.0) == pytest.approx(0.1)  # 0.85: the last point
    assert sorted(set(np.round(frac.decode_array(np.linspace(0, 1, 101)), 9))) == [0.1, 0.35, 0.6, 0.85]


@pytest.mark.parametrize("low, high", [(1, 4), (10, 13), (1, 1000)])
def test_an_integer_on_a_logarithmic_scale_gives_each_value_the_stretch_of_the_logarithm_closest_to_it(low, high):
    """Each integer k takes the coordinates whose value rounds to it, [log(k − ½), log(k + ½)] on the logarithm, its
    ends included, as an integer drawn on a logarithmic scale by the framework."""
    domain = Domain()
    domain.define_integer("k", low, high, log=True)
    leaf = build_layout(domain).numeric[0]
    count = 200_000
    values = leaf.decode_array((np.arange(count) + 0.5) / count)
    span = math.log(high + 0.5) - math.log(low - 0.5)
    for k in sorted({low, low + 1, high - 1, high}):
        expected = (math.log(k + 0.5) - math.log(k - 0.5)) / span
        assert np.mean(values == k) == pytest.approx(expected, abs=1e-4)
    for k in range(low, min(high, low + 50) + 1):
        assert leaf.decode(leaf.encode(k)) == k
        assert leaf.snap_array(np.array([leaf.encode(k)]))[0] == pytest.approx(leaf.encode(k))


def test_subsets_keep_their_sizes():
    layout = build_layout(_mixed_domain())
    rng = np.random.default_rng(2)
    xn = rng.random((200, layout.d_x))
    xc = np.stack([rng.integers(0, leaf.absent, 200) for leaf in layout.categorical], axis=1)
    _, xc = layout.canonical(xn, xc, rng)
    for move in layout.moves:
        if move.kind == "subset":
            sizes = (xc[:, move.slots] == 1).sum(1)
            assert sizes.min() >= move.min_size and sizes.max() <= move.max_size


# ---------------------------------------------------------------- kernel and model

def _model_inputs(domain, count=25, seed=0):
    layout = build_layout(domain)
    solutions = _random_solutions(domain, count, seed)
    encoded = [layout.encode(s) for s in solutions]
    xn = np.array([e[0] for e in encoded]).reshape(count, layout.d_x)
    xc = np.array([e[1] for e in encoded], dtype=np.int64).reshape(count, layout.d_h)
    y = np.random.default_rng(seed).normal(size=count)
    return layout, xn, xc, y


def test_kernel_is_positive_semidefinite(domain):
    layout, xn, xc, _ = _model_inputs(domain, 40)
    rng = np.random.default_rng(0)
    for lam in (0.0, 0.3, 1.0):
        h = Hyperparameters(rng.uniform(0.05, 3, layout.d_x), rng.uniform(0.05, 3, layout.d_h), lam=lam)
        onehot = one_hot(xc, layout.cardinalities)
        value = kernel(xn, onehot, xn, onehot, h, layout.cardinalities).value
        assert np.allclose(np.diag(value), 1.0)
        assert np.linalg.eigvalsh(value).min() > -1e-8


@pytest.mark.parametrize("deterministic", [False, True])
def test_fit_gradient_matches_finite_differences(deterministic):
    layout, xn, xc, y = _model_inputs(_mixed_domain(), 20)
    objective = _Objective(xn, xc, y, layout.cardinalities, deterministic)
    rng = np.random.default_rng(4)
    lows = np.array([b[0] for b in objective.bounds()])
    highs = np.array([b[1] for b in objective.bounds()])
    theta = np.clip(rng.normal(0, 0.5, objective.size), lows, highs)
    _, gradient = objective(theta)
    numeric = np.empty_like(theta)
    for i in range(theta.size):
        step = np.zeros_like(theta)
        step[i] = 1e-6
        numeric[i] = (objective(theta + step)[0] - objective(theta - step)[0]) / 2e-6
    assert np.allclose(gradient, numeric, rtol=1e-4, atol=1e-5)


def test_posterior_and_log_ei_gradients_match_finite_differences():
    layout, xn, xc, y = _model_inputs(_mixed_domain(), 20)
    model = fit(xn, xc, y, layout.cardinalities, False)
    rng = np.random.default_rng(6)
    points_n = rng.random((5, layout.d_x))
    points_c = xc[:5].copy()
    _, _, mean_gradient, variance_gradient = model.posterior(points_n, points_c, gradient=True)
    best = float(y.min())
    _, grad = log_ei(model, best, points_n, points_c, gradient=True)
    for i in range(layout.d_x):
        step = np.zeros_like(points_n)
        step[:, i] = 1e-6
        up = model.posterior(points_n + step, points_c)
        down = model.posterior(points_n - step, points_c)
        assert np.allclose(mean_gradient[:, i], (up[0] - down[0]) / 2e-6, rtol=1e-4, atol=1e-6)
        assert np.allclose(variance_gradient[:, i], (up[1] - down[1]) / 2e-6, rtol=1e-4, atol=1e-6)
        above = log_ei(model, best, points_n + step, points_c)[0]
        below = log_ei(model, best, points_n - step, points_c)[0]
        assert np.allclose(grad[:, i], (above - below) / 2e-6, rtol=1e-4, atol=1e-5)


def test_log_ei_far_from_the_best_has_a_finite_gradient():
    layout, xn, xc, y = _model_inputs(_mixed_domain(), 20)
    model = fit(xn, xc, y, layout.cardinalities, True)
    value, grad = log_ei(model, float(y.min()) - 60.0, xn[:3] * 0.9 + 0.05, xc[:3], gradient=True)
    assert np.all(np.isfinite(value)) and np.all(np.isfinite(grad))


def _exact_log_h(z: float) -> float:
    """log(φ(z) + z Φ(z)) with 60 digits. For z <= -1, h(z) = φ(z) (1 − |z| R(|z|)), with Mills' ratio R written as
    Laplace's continued fraction; above, the plain formula, which does not cancel there."""
    if z > -1.0:
        return math.log(math.exp(-0.5 * z * z) / math.sqrt(2 * math.pi) + z * float(ndtr(z)))
    getcontext().prec = 60
    x = Decimal(-z)
    tail = Decimal(0)
    for k in range(6000, 0, -1):
        tail = Decimal(k) / (x + tail)
    mills = 1 / (x + tail)
    log_phi = -x * x / 2 - (2 * Decimal(math.pi)).ln() / 2
    return float(log_phi + (1 - x * mills).ln())


@pytest.mark.parametrize("z", [5.0, 1.0, 0.0, -0.5, -1.0, -1.0000001, -3.0, -10.0, -40.0, -1e3, -1e8, -1e10])
def test_log_h_matches_its_definition(z):
    assert float(log_h(np.array([z]))[0]) == pytest.approx(_exact_log_h(z), rel=1e-9, abs=1e-9)


def test_the_noise_stays_above_its_floor():
    """A smooth function seen without noise takes the noise down to its lower bound, never below."""
    x = np.random.default_rng(0).random((60, 2))
    y = ((x - 0.4) ** 2).sum(1)
    y = (y - y.mean()) / y.std()
    model = fit(x, np.zeros((60, 0), dtype=np.int64), y, np.zeros(0, dtype=np.int64), False)
    assert NOISE_BOUNDS[0] * (1 - 1e-9) <= model.h.noise < 1e-4


@pytest.mark.parametrize("d_x, d_h", [(1, 0), (3, 1), (20, 10), (100, 0)])
def test_the_prior_of_the_length_scales_grows_with_the_dimensions(d_x, d_h):
    """LogNormal(√2 + ln(D)/2, √3) on every length scale (Hvarfner et al., 2024, eq. 4), D counting both blocks; the
    fit starts from its mode, exp(μ − σ²)."""
    xn = np.random.default_rng(0).random((4, d_x))
    xc = np.zeros((4, d_h), dtype=np.int64)
    cardinalities = np.full(d_h, 3, dtype=int)
    objective = _Objective(xn, xc, np.zeros(4), cardinalities, True)
    dimensions = d_x + d_h
    assert objective.mu == pytest.approx(math.sqrt(2) + math.log(dimensions) / 2)
    assert objective.sigma == pytest.approx(math.sqrt(3))
    assert objective.prior_mode() == pytest.approx(math.sqrt(2) + math.log(dimensions) / 2 - 3)


def test_the_values_are_standardized_then_yeo_johnson_then_standardized_again():
    """A skewed set of values, as the errors of a model with a few very bad settings, comes out of the transformation
    close to symmetric and in the same order."""
    from scipy.stats import skew, yeojohnson

    y = np.exp(np.random.default_rng(3).normal(0, 1.5, 200))
    out = transform_values(y)
    standardized = (y - y.mean()) / y.std()
    expected, _ = yeojohnson(standardized)
    expected = (expected - expected.mean()) / expected.std()
    assert np.allclose(out, expected)
    assert abs(skew(out)) < abs(skew(standardized)) / 4
    assert np.array_equal(np.argsort(out), np.argsort(y))
    assert out.mean() == pytest.approx(0.0, abs=1e-12) and out.std() == pytest.approx(1.0)


def test_a_failed_fit_is_logged_and_keeps_the_starting_parameters(monkeypatch, caplog):
    layout, xn, xc, y = _model_inputs(_mixed_domain(), 12)

    def fails(*args, **kwargs):
        raise ValueError("forced to fail")

    monkeypatch.setattr(model_module, "minimize", fails)
    with caplog.at_level(logging.WARNING, logger="metagen_logger"):
        model = fit(xn, xc, y, layout.cardinalities, False)
    assert any("forced to fail" in record.getMessage() for record in caplog.records)
    objective = _Objective(xn, xc, y, layout.cardinalities, False)
    assert np.allclose(np.log(model.h.numeric_lengths), objective.prior_mode())


# ---------------------------------------------------------------- trust region

def test_region_shrinks_after_failures_and_restarts():
    start, dimensions = 5, 4
    fitness = [5.0, 4.0, 3.0, 6.0, 7.0] + [10.0] * 4  # four failures: one halving
    assert replay_region(fitness, start, dimensions).length == pytest.approx(L_INIT / 2)
    halvings = next(k for k in range(1, 20) if L_INIT / 2 ** k < L_MIN)  # the first length below the minimum
    fitness = [5.0, 4.0, 3.0, 6.0, 7.0] + [10.0] * (4 * halvings)
    region = replay_region(fitness, start, dimensions)
    assert region.restart and region.restarts == 1
    # The proposal after the restart opens a new local run around it.
    after = replay_region(fitness + [20.0], start, dimensions)
    assert not after.restart and after.center == len(fitness) and after.length == L_INIT


def test_region_grows_after_successes_and_follows_the_best():
    fitness = [5.0, 4.0, 3.0, 6.0, 7.0, 2.0, 1.0, 0.5]
    region = replay_region(fitness, 5, 4)
    assert region.length == pytest.approx(min(2 * L_INIT, L_MAX)) and region.center == 7


def test_a_tie_with_the_center_is_a_failure():
    """Only a strict improvement is a success: three values equal to the best do not grow the region nor move it."""
    fitness = [5.0, 4.0, 3.0, 6.0, 7.0, 3.0, 3.0, 3.0]
    region = replay_region(fitness, 5, 10)
    assert region.length == L_INIT and region.center == 2


def test_the_box_of_the_region_is_longer_along_the_longer_length_scales():
    """Side ``ℓ_i L / (Π ℓ_j)^(1/d)`` (Eriksson et al., 2019): proportional to each length scale, with the volume of a
    cube of side L, and cut to the unit cube."""
    center = np.array([0.5, 0.5, 0.995])
    lengths = np.array([2.0, 8.0, 0.5])
    low, high = region_bounds(center, 0.1, lengths)
    weights = lengths / math.exp(np.log(lengths).mean())
    assert np.allclose(weights, [1.0, 4.0, 0.25])
    assert np.allclose(low, [0.45, 0.3, 0.9825]) and np.allclose(high, [0.55, 0.7, 1.0])
    assert high[1] - low[1] == pytest.approx(4 * (high[0] - low[0]))


def _away_from_the_center(seed: int):
    """A process fitted to ten categorical variables whose values improve the more of them differ from a center, and
    that center: the acquisition would take a search as far from it as it is allowed to go."""
    domain = Domain()
    for i in range(10):
        domain.define_categorical(f"c{i}", list(range(5)))
    layout = build_layout(domain)
    rng = np.random.default_rng(seed)
    center = rng.integers(0, 5, layout.d_h)
    xc = rng.integers(0, 5, (60, layout.d_h))
    xc[0] = center
    y = -(xc != center).sum(1).astype(float)
    y = (y - y.mean()) / y.std()
    model = fit(np.zeros((60, 0)), xc, y, layout.cardinalities, True)
    return layout, model, center, float(y.min())


@pytest.mark.parametrize("seed", range(3))
def test_candidates_and_proposals_stay_within_the_hamming_radius(seed):
    layout, model, center, best = _away_from_the_center(seed)
    length = 0.15
    radius = hamming_radius(length, layout.d_h)
    assert radius == 2
    proposer = Proposer(layout, model, best, (np.zeros(0), center), length, SearchOptions(n_candidates=256),
                        np.random.default_rng(seed))
    _, candidates = proposer.candidates()
    assert ((candidates != center).sum(1) <= radius).all()
    _, proposed = proposer.propose(set())
    assert 1 <= int((proposed != center).sum()) <= radius
    # Without a region the search goes further.
    free = Proposer(layout, model, best, (np.zeros(0), center), None, SearchOptions(n_candidates=256),
                    np.random.default_rng(seed))
    assert int((free.propose(set())[1] != center).sum()) > radius


def test_a_local_search_stops_after_three_steps_in_a_row_without_improvement():
    """Steps that improve reset the count: two improving steps and three that do not make five."""
    layout, xn, xc, y = _model_inputs(_mixed_domain(), 12)
    model = fit(xn, xc, y, layout.cardinalities, True)
    proposer = Proposer(layout, model, float(y.min()), (xn[0], xc[0]), None, SearchOptions(),
                        np.random.default_rng(0))
    calls = []

    def categorical_step(xn_row, xc_row, value):
        calls.append(value)
        return xn_row, xc_row.copy(), value + (1.0 if len(calls) <= 2 else 0.0)

    proposer._categorical_step = categorical_step  # type: ignore[method-assign]
    proposer._numeric_step = lambda xn_row, xc_row, value: (xn_row, xc_row, value)  # type: ignore[method-assign]
    _, _, value = proposer.local_search(xn[0], xc[0], 0.0)
    assert len(calls) == 5 and value == 2.0


# ---------------------------------------------------------------- runs

def _sphere(solution) -> float:
    return (solution["x"] - 0.3) ** 2 + (solution["y"] - 7) ** 2 / 100 + (0 if solution["c"] == "b" else 1)


def _small_domain():
    d = Domain()
    d.define_real("x", -1.0, 1.0)
    d.define_integer("y", 0, 20)
    d.define_categorical("c", ["a", "b", "c"])
    return d


def test_runs_are_reproducible():
    results = []
    for _ in range(2):
        algorithm = GaussianProcessSearch(_small_domain(), _sphere, max_evaluations=25, seed=11)
        best = algorithm.run()
        results.append((best.get_fitness(), [r["best"] for r in algorithm.history]))
    assert results[0] == results[1]


def test_a_resumed_run_ends_where_an_uninterrupted_one_does(tmp_path):
    expected = GaussianProcessSearch(_small_domain(), _sphere, max_iterations=12, seed=3).run().get_fitness()
    path = str(tmp_path / "gp.ckpt")
    stopped = GaussianProcessSearch(_small_domain(), _sphere, max_iterations=12, seed=3, checkpoint=path)
    calls = {"n": 0}

    def stop_after_some(solution):
        calls["n"] += 1
        if calls["n"] == 16:
            stopped.request_stop()
        return _sphere(solution)

    stopped.fitness_function = stop_after_some
    stopped.run()
    assert os.path.exists(path)
    resumed = GaussianProcessSearch.resume(path, _sphere)
    assert resumed.run().get_fitness() == expected


@pytest.mark.parametrize("which", ["full", "mixed"])
def test_runs_on_every_kind_of_variable(which):
    domain = build_full_domain() if which == "full" else _mixed_domain()
    algorithm = GaussianProcessSearch(domain, _fitness, max_evaluations=14, seed=0, n_preliminary_samples=256)
    best = algorithm.run()
    assert algorithm.evaluations == 14 and math.isfinite(best.get_fitness())


def test_it_improves_on_its_initial_design():
    algorithm = GaussianProcessSearch(_small_domain(), _sphere, max_evaluations=40, seed=0)
    best = algorithm.run()
    initial = min(r["best"] for r in algorithm.history[:1])
    assert best.get_fitness() < initial and best.get_fitness() < 0.05


def test_conditional_variables_subsets_and_permutations_stay_valid_and_the_search_finds_the_optimum():
    domain = Domain()
    domain.define_categorical("solver", ["sgd", "adam"])
    domain.define_real("momentum", 0.0, 0.99)
    domain.set_condition("momentum", "solver", ["sgd"])
    domain.define_real("lr", 1e-5, 1e-1, log=True)
    domain.define_integer("units", 4, 512, log=True)
    domain.define_subset("features", list("abcdef"), min_size=2, max_size=4)
    domain.define_permutation("order", [1, 2, 3, 4])
    seen = []

    def fitness(solution):
        seen.append(solution)
        value = abs(math.log10(solution["lr"]) + 3) + abs(math.log2(solution["units"]) - 6) / 6
        value += len(solution["features"]) * 0.1
        value += 0 if solution["solver"] == "adam" else 1 - solution["momentum"]
        return value

    best = GaussianProcessSearch(domain, fitness, max_evaluations=40, seed=1).run()
    core = domain.get_core()
    for solution in seen:
        assert 2 <= len(solution["features"]) <= 4
        assert sorted(solution["order"]) == [1, 2, 3, 4]
        assert 1e-5 <= solution["lr"] <= 1e-1 and 4 <= solution["units"] <= 512
        assert core.check("features", list(solution["features"]))
    assert best.get_fitness() < 0.6


@pytest.mark.parametrize("define", [
    lambda domain: domain.define_integer("k", 1, 6, step=2),
    lambda domain: domain.define_integer("k", 0, 10, step=4),
    lambda domain: domain.define_real("k", 0.0, 1.0, step=0.3),
], ids=["integer 1..6 step 2", "integer 0..10 step 4", "real 0..1 step 0.3"])
def test_a_step_that_does_not_divide_the_range_proposes_values_on_the_grid(define):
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


def test_an_integer_with_billions_of_values_is_searched():
    domain = Domain()
    domain.define_integer("seed", 0, 2 ** 31 - 1)
    domain.define_real("x", -1.0, 1.0)
    target = 10 ** 9
    best = GaussianProcessSearch(domain, lambda solution: solution["x"] ** 2 + abs(solution["seed"] - target) / target,
                                 max_evaluations=25, seed=0).run()
    assert 0 <= best["seed"] <= 2 ** 31 - 1


def test_the_permutation_proposed_is_that_of_the_best_solution_moved_by_one_swap():
    domain = Domain()
    domain.define_permutation("order", [1, 2, 3, 4, 5, 6])
    domain.define_real("x", -1.0, 1.0)

    def fitness(solution):
        return solution["x"] ** 2 + sum(abs(a - b) for a, b in zip(solution["order"], [1, 2, 3, 4, 5, 6]))

    search = GaussianProcessSearch(domain, fitness, max_evaluations=15, seed=4)
    search.run()
    history = list(search.current_solutions)
    best = min(history, key=lambda solution: solution.get_fitness())
    for seed in range(10):
        set_seed(seed)
        proposed = search.propose(history)
        moved = [i for i, (a, b) in enumerate(zip(proposed["order"], best["order"])) if a != b]
        assert len(moved) == 2
        assert sorted(proposed["order"]) == [1, 2, 3, 4, 5, 6]


def test_a_domain_of_permutations_alone_is_searched_from_the_best_solution():
    """With no coordinate in the model, every proposal is the permutation of the best solution moved by one swap,
    alone and in a batch."""
    domain = Domain()
    domain.define_permutation("order", [1, 2, 3, 4, 5])
    target = [1, 2, 3, 4, 5]

    def fitness(solution):
        return sum(abs(a - b) for a, b in zip(solution["order"], target))

    search = GaussianProcessSearch(domain, fitness, max_evaluations=15, seed=0)
    search.run()
    assert search.evaluations == 15
    history = list(search.current_solutions)
    best = min(history, key=lambda solution: solution.get_fitness())
    for proposed in search.propose_batch(history, 3):
        moved = [i for i, (a, b) in enumerate(zip(proposed["order"], best["order"])) if a != b]
        assert len(moved) == 2
        assert sorted(proposed["order"]) == target


# ---------------------------------------------------------------- the batch of the global model

def test_a_batch_of_one_is_the_sequential_proposal():
    search = GaussianProcessSearch(_small_domain(), _sphere, max_evaluations=15, seed=2)
    search.run()
    history = list(search.current_solutions)
    set_seed(7)
    alone = search.propose(history)
    set_seed(7)
    batch = search.propose_batch(history, 1)
    assert len(batch) == 1 and repr(batch[0]) == repr(alone)


def test_a_batch_proposes_distinct_solutions_none_of_them_evaluated():
    search = GaussianProcessSearch(_small_domain(), _sphere, max_evaluations=15, seed=2)
    search.run()
    history = list(search.current_solutions)
    layout = search.layout
    evaluated = {Layout.key(*layout.encode(solution)) for solution in history}
    set_seed(8)
    batch = search.propose_batch(history, 4)
    keys = [Layout.key(*layout.encode(solution)) for solution in batch]
    assert len(set(keys)) == 4 and not set(keys) & evaluated


def test_each_proposal_of_a_batch_sees_the_ones_before_it_at_the_best_value(monkeypatch):
    """The constant liar (Ginsbourger et al., 2010, CL-min): the k-th proposal of a batch comes from a process with
    the k − 1 before it added at the best transformed value, with the parameters of the first fit."""
    search = GaussianProcessSearch(_small_domain(), _sphere, max_evaluations=15, seed=2)
    search.run()
    history = list(search.current_solutions)
    seen = []

    class Recording(Proposer):
        def __init__(self, layout, model, best_value, *args, **kwargs):
            seen.append((model, best_value))
            super().__init__(layout, model, best_value, *args, **kwargs)

    monkeypatch.setattr(search_module, "Proposer", Recording)
    batch = search.propose_batch(history, 3)
    assert len(seen) == 3
    first, best_value = seen[0]
    assert first.xn.shape[0] == len(history)
    layout = search.layout
    for k, (model, value) in enumerate(seen):
        assert value == best_value and model.h is first.h
        assert model.xn.shape[0] == len(history) + k
        assert np.allclose(model.y[len(history):], best_value)
        for j in range(k):
            pending_n, pending_c = layout.encode(batch[j])
            assert np.allclose(model.xn[len(history) + j], pending_n)
            assert np.array_equal(model.xc[len(history) + j], pending_c)
