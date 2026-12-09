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
from contextlib import AbstractContextManager
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, cast
import warnings

import numpy as np

from metagen.framework import Domain, Solution
from metagen.framework.rng import get_numpy_rng
from metagen.metaheuristics._parameters import require_integer
from metagen.metaheuristics.base import Metaheuristic
from metagen.metaheuristics.gp.acquisition import Proposer, SearchOptions, hamming_radius, replay_region
from metagen.metaheuristics.gp.encoding import Layout, build_layout
from metagen.metaheuristics.gp.model import GaussianProcess, fit, transform_values
from metagen.metaheuristics.racing import Racing
from metagen.metaheuristics.tools import random_exploration, solution_class

#: Past this many solutions evaluated, the process is fitted only to those near the trust region and the best ones.
LOCAL_DATA = 300
#: The best solutions the process always sees past ``LOCAL_DATA``.
BEST_KEPT = 50


def _one_blas_thread() -> AbstractContextManager:
    """
    A context in which NumPy's BLAS runs on one thread.

    The fit and the search of the acquisition make thousands of operations on matrices of a few
    dozen rows, where a BLAS that spreads each one over several threads spends its time
    synchronizing them.
    """
    # Measured on a Mac with OpenBLAS (3 threads): 100 evaluations on a function of two variables
    # took 59.6 s, and 1.1 s on one thread. threadpoolctl is a dependency of the package since
    # F-85: it was optional, and a run without it gave the same results between 8 and 54 times
    # slower, with no warning. Imported here so that importing the package does not pay for it
    # (O-14).
    from threadpoolctl import threadpool_limits

    return cast(AbstractContextManager, threadpool_limits(limits=1, user_api="blas"))


def _evaluated(solution: Solution, fitness_function: Callable[[Solution], float]) -> Solution:
    """A solution evaluated, in a worker of a distributed run."""
    solution.evaluate(fitness_function)
    return solution


class GaussianProcessSearch(Metaheuristic):
    """
    Bayesian optimization with a Gaussian process (Jones et al., 1998; Snoek et al., 2012; the
    references are on the page of this class), which suits a fitness function that is expensive
    to evaluate and a budget of a few hundred evaluations, such as tuning the
    hyperparameters of a model.

    It starts from ``population_size`` solutions of a scrambled Sobol sequence. Then, every
    iteration, it fits a Gaussian process to the solutions evaluated so far and evaluates the
    one solution that maximizes the logarithm of the expected improvement over the best,
    within a trust region:

    - **A solution becomes two blocks.** Numbers go to a unit cube, one dimension per real,
      integer or number with a step, on a logarithmic scale if the definition says so; an
      integer or a number with a step is searched on its grid. Categories go to a block of their
      own, one dimension per categorical variable and one per element of a subset, in or out;
      only sizes the definition of a subset allows are proposed. A dynamic structure adds its
      length and one set of dimensions per position it may hold. A conditional variable whose
      condition does not hold, and a position past the length of a structure, take a fixed
      value, so that two solutions that both leave it out do not differ on it.
    - **The model** mixes a Matérn 5/2 kernel on the numbers with an exponentiated overlap
      kernel on the categories, as a learned blend of their sum and their product, with one
      length scale per dimension. The length scales have a log-normal prior that grows with the
      number of dimensions, and they are fitted with the noise and the blend by maximizing their
      posterior. The values are standardized and made closer to normal by a Yeo-Johnson
      transformation before the fit.
    - **The trust region** is a box around the best solution of the current local run, with a
      Hamming radius on the categories. It doubles after three improvements in a row, halves
      after as many evaluations without one as there are dimensions, and when it becomes too
      small the next solution is sought over the whole domain and a new local run starts there.
      Everything about it is worked out again from the history at every iteration.
    - **The next solution** comes from local searches started from the best of
      ``n_preliminary_samples`` points of the region: they alternate a step of gradient ascent on
      the numbers with a move to a random neighbor on the categories, where a subset gains,
      loses or swaps one element.
    - A permutation has no place in the model: the next solution takes the one of the best
      solution, moved by one swap.

    A run costs ``population_size + max_iterations`` evaluations. Fitting the process grows
    with the cube of the number of solutions it sees, so each iteration costs more than the one
    before; past 300 solutions, while the search stays within a trust region, it sees only
    those near it and the 50 best. Under the global distribution model an iteration fits one
    process to the solutions evaluated and proposes one solution per slice, each one with those proposed before it taken as
    evaluated at the best value so far (a constant liar), so that they differ; the slices
    evaluate them, and an iteration costs as many evaluations as there are slices. The global
    model is the one that suits this metaheuristic: under the islands model each island
    proposes from its share of the solutions, which does not keep the order they were evaluated
    in, so its trust region seldom shrinks or restarts.

    :param domain: The problem domain that defines the solution space
    :type domain: Domain
    :param fitness_function: Function to evaluate solutions
    :type fitness_function: Callable[[Solution], float]
    :param max_iterations: Iterations to run, one evaluation each, defaults to 100. With
        ``max_evaluations`` and no value, the iterations the budget buys after the start;
        with ``timeout`` alone, 100
    :type max_iterations: int or None, optional
    :param population_size: Solutions of the Sobol sequence evaluated to start with, defaults
        to 10
    :type population_size: int, optional
    :param n_preliminary_samples: Points of the trust region scored before the local
        searches, defaults to 2048
    :type n_preliminary_samples: int, optional
    :param n_local_search: Local searches per iteration, defaults to 10
    :type n_local_search: int, optional
    :param deterministic_objective: Whether the fitness function gives the same value every
        time for the same solution: the model then fits no noise. Defaults to False
    :type deterministic_objective: bool, optional
    {options_of_a_run}

    **Code example**

    .. code-block:: python

        from metagen.framework import Domain
        from metagen.metaheuristics import GaussianProcessSearch

        domain = Domain()
        domain.define_integer("max_depth", 1, 20)
        domain.define_real("learning_rate", 0.001, 0.1, log=True)
        domain.define_categorical("criterion", ["gini", "entropy"])

        def fitness_function(solution):
            return (solution["max_depth"] - 7) ** 2 + solution["learning_rate"]

        search = GaussianProcessSearch(domain, fitness_function, max_evaluations=40, seed=0)
        best_solution = search.run()
    """
    # MetaGen's own Gaussian process, written from the papers it cites with no code from Optuna,
    # whose translation it replaces (decision D1 of metagen-auditoria/mediciones/gp2/SPEC.md,
    # 4 Dec 2026). The configuration is candidate A of the second round of measurements
    # (INFORME.md, section 10): noise floor 1e-6, one start of the fit, prior scaled with the
    # dimensions. The trust region is replayed from the history at every iteration rather than
    # kept on self, and the encoding of each solution is a cache, not state (F-40).

    default_max_iterations = 100

    def __init__(self, domain: Domain, fitness_function: Callable[[Solution], float],
                 max_iterations: Optional[int] = None, population_size: int = 10,
                 n_preliminary_samples: int = 2048, n_local_search: int = 10,
                 deterministic_objective: bool = False, distributed: bool = False, log_dir: Optional[str] = None,
                 seed: Optional[int] = None, distribution_model: str = "global",
                 checkpoint: Optional[str] = None, checkpoint_every: int = 1, history: Optional[str] = None,
                 max_evaluations: Optional[int] = None, timeout: Optional[float] = None,
                 initial_solutions: Optional[Sequence[Mapping[str, Any]]] = None, racing: Optional[Racing] = None,
                 refit: Optional[Callable[[Solution], Any]] = None) -> None:
        require_integer("n_preliminary_samples", n_preliminary_samples, 1)
        require_integer("n_local_search", n_local_search, 2)
        super().__init__(domain, fitness_function, population_size=population_size, warmup_iterations=0,
                         distributed=distributed, log_dir=log_dir, seed=seed, distribution_model=distribution_model,
                         checkpoint=checkpoint, checkpoint_every=checkpoint_every, history=history,
                         max_evaluations=max_evaluations, timeout=timeout, initial_solutions=initial_solutions,
                         racing=racing, refit=refit)
        self.max_iterations: Optional[int] = self._iterations(
            max_iterations, self.default_max_iterations,
            horizon=lambda budget: max(1, budget - population_size))
        self.n_preliminary_samples = n_preliminary_samples
        self.n_local_search = n_local_search
        self.deterministic_objective = bool(deterministic_objective)
        # The layout of the domain and the encoding of each solution evaluated, by identity with
        # the solution to tell a reused id apart: a cache, not state. "_points" is one of the
        # names a checkpoint and the description of a run leave out (F-84).
        self._points: Dict[str, Any] = {}

    def _reset_run_state(self) -> None:
        super()._reset_run_state()
        self._points = {}

    def _worker_copy(self) -> "GaussianProcessSearch":
        worker = cast(GaussianProcessSearch, super()._worker_copy())
        worker._points = {}
        return worker

    def _cache(self) -> Dict[str, Any]:
        cache = self.__dict__.setdefault("_points", {})
        if "layout" not in cache:
            cache["layout"] = build_layout(self.domain)
            cache["codes"] = {}
        return cast(Dict[str, Any], cache)

    @property
    def layout(self) -> Layout:
        """How the solutions of the domain map to the two blocks of the model."""
        return cast(Layout, self._cache()["layout"])

    def _encoded(self, solutions: Sequence[Solution]) -> Tuple[np.ndarray, np.ndarray]:
        """The numeric coordinates (n, d_x) and categorical codes (n, d_h) of some solutions."""
        cache = self._cache()
        layout: Layout = cache["layout"]
        codes: Dict[int, Tuple[Solution, np.ndarray, np.ndarray]] = cache["codes"]
        rows_n, rows_c = [], []
        for solution in solutions:
            entry = codes.get(id(solution))
            if entry is None or entry[0] is not solution:
                xn, xc = layout.encode(solution)
                entry = (solution, xn, xc)
                codes[id(solution)] = entry
            rows_n.append(entry[1])
            rows_c.append(entry[2])
        return (np.array(rows_n).reshape(len(solutions), layout.d_x),
                np.array(rows_c, dtype=np.int64).reshape(len(solutions), layout.d_h))

    def initialize(self, num_solutions: int = 10) -> Tuple[List[Solution], Solution]:
        """
        Evaluate ``num_solutions`` points of a scrambled Sobol sequence over the two blocks.

        :param num_solutions: How many solutions to evaluate.
        :type num_solutions: int
        :return: The solutions and the best of them.
        :rtype: Tuple[List[Solution], Solution]
        """
        from scipy.stats import qmc

        layout = self.layout
        rng = get_numpy_rng()
        dimensions = layout.d_x + layout.d_h
        if dimensions == 0:
            return random_exploration(self.domain, self.fitness_function, num_solutions)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a number of points that is not a power of two
            unit = qmc.Sobol(dimensions, scramble=True, seed=int(rng.integers(0, 2 ** 31 - 1))).random(num_solutions)
        xn = unit[:, :layout.d_x]
        xc = np.zeros((num_solutions, layout.d_h), dtype=np.int64)
        for j, leaf in enumerate(layout.categorical):
            xc[:, j] = np.minimum((unit[:, layout.d_x + j] * len(leaf.categories)).astype(np.int64),
                                  len(leaf.categories) - 1)
        xn, xc = layout.canonical(xn, xc, rng)
        population = []
        for i in range(num_solutions):
            template = solution_class(self.domain)(self.domain) if layout.has_permutations else None
            solution = layout.decode(xn[i], xc[i], template=template, rng=rng)
            solution.evaluate(self.fitness_function)
            population.append(solution)
        return population, min(population, key=Solution.get_fitness)

    def iterate(self, solutions: List[Solution]) -> Tuple[List[Solution], Solution]:
        """
        Fit a Gaussian process to the solutions evaluated so far, evaluate the solution that
        maximizes the logarithm of the expected improvement within the trust region and add it
        to them.
        """
        history = list(solutions)
        with _one_blas_thread():
            candidate = self.propose(history)
        candidate.evaluate(self.fitness_function)
        history.append(candidate)
        return history, min(self._best_so_far(), candidate, key=Solution.get_fitness)

    def propose(self, history: List[Solution]) -> Solution:
        """
        The next solution to evaluate, unevaluated.

        :param history: The solutions evaluated so far.
        :type history: List[Solution]
        :return: The solution that maximizes the acquisition.
        :rtype: Solution
        """
        return self.propose_batch(history, 1)[0]

    def propose_batch(self, history: List[Solution], count: int) -> List[Solution]:
        """
        The next ``count`` solutions to evaluate, unevaluated. One process is fitted to the
        history; each solution maximizes the acquisition with the ones proposed before it
        taken as evaluated at the best value so far, so that the next one looks elsewhere.

        :param history: The solutions evaluated so far.
        :type history: List[Solution]
        :param count: How many solutions to propose.
        :type count: int
        :return: The solutions, in the order they were proposed.
        :rtype: List[Solution]
        """
        # The constant liar is CL-min of Ginsbourger et al. (2010): the pending solutions take the
        # best transformed value the process saw, and the kernel is not fitted again for them,
        # only its posterior is worked out. The trust region is that of the history for the whole
        # batch. With one solution this is the sequential proposal, draw for draw.
        layout = self.layout
        rng = get_numpy_rng()
        xn, xc = self._encoded(history)
        fitness = np.array([solution.get_fitness() for solution in history], dtype=float)
        y = transform_values(fitness)
        dimensions = max(layout.d_x + layout.d_h, 1)
        start = min(self.population_size, len(history))
        region = replay_region(fitness.tolist(), start, dimensions)
        global_best = int(np.argmin(y))
        if layout.d_x + layout.d_h == 0:
            # Nothing to model, only permutations: each proposal is that of the best solution moved by one swap.
            return [layout.decode(xn[global_best], xc[global_best], template=history[global_best], rng=rng)
                    for _ in range(count)]
        center: int
        length: Optional[float]
        if region.restart:
            center, length = global_best, None
        else:
            center, length = region.center, region.length
        chosen = self._data(xn, xc, y, center, length, layout)
        model = fit(xn[chosen], xc[chosen], y[chosen], layout.cardinalities, self.deterministic_objective)
        best_value = float(y[chosen].min())
        options = SearchOptions(n_candidates=self.n_preliminary_samples, n_local_search=self.n_local_search)
        evaluated = {Layout.key(xn[i], xc[i]) for i in range(len(history))}
        candidates = []
        for number in range(count):
            proposer = Proposer(layout, model, best_value, (xn[center], xc[center]), length, options, rng)
            point_n, point_c = proposer.propose(evaluated)
            candidates.append(layout.decode(point_n, point_c, template=history[global_best], rng=rng))
            if number + 1 < count:
                evaluated.add(Layout.key(point_n, point_c))
                model = GaussianProcess(np.vstack([model.xn, point_n[None, :]]), np.vstack([model.xc, point_c[None, :]]),
                                        np.append(model.y, best_value), model.cardinalities, model.h)
        return candidates

    def _data(self, xn: np.ndarray, xc: np.ndarray, y: np.ndarray, center: int, length: Optional[float],
              layout: Layout) -> np.ndarray:
        """
        The solutions the process is fitted to: all of them up to ``LOCAL_DATA``; past it, those
        within a box of twice the side of the region (equal sides, before the length scales are
        known) and twice its Hamming radius, and the ``BEST_KEPT`` best.
        """
        n = len(y)
        if n <= LOCAL_DATA or length is None:
            return np.arange(n)
        near = np.ones(n, dtype=bool)
        if layout.d_x:
            near &= (np.abs(xn - xn[center]) <= length).all(1)
        if layout.d_h:
            near &= (xc != xc[center]).sum(1) <= 2 * hamming_radius(length, layout.d_h)
        best = np.argsort(y, kind="stable")[:BEST_KEPT]
        near[best] = True
        return np.nonzero(near)[0]

    def _launch_distributed_method(self, method: Callable) -> Tuple[List[Solution], Solution]:
        """
        Under the global distribution model, an iteration is proposed on the driver, from the
        whole history, and only its evaluations run on Ray, one solution per slice. The
        initialization and the islands model go as in every metaheuristic.
        """
        if method.__name__ != "iterate" or self.current_iteration == -1 or self.distribution_model != "global":
            return super()._launch_distributed_method(method)
        from metagen.metaheuristics.distributed_tools import assign_load_equally, scatter
        history = list(self.current_solutions)
        self.distributed_slices = len(assign_load_equally(len(history), self.minimum_slice))
        with _one_blas_thread():
            candidates = self.propose_batch(history, self.distributed_slices)
        evaluated = scatter(_evaluated, [(candidate, self.fitness_function) for candidate in candidates], counted=1)
        return history + evaluated, min([self._best_so_far(), *evaluated], key=Solution.get_fitness)

    def select_survivors(self, parents: List[Solution], offspring: List[Solution]) -> List[Solution]:
        """
        The population is every solution evaluated, so under the global distribution model the
        next one is the solutions every slice returned, merged without duplicates.
        """
        return list({individual: None for individual in [*parents, *offspring]})

    def stopping_criterion(self) -> bool:
        """Stop once the iterations the run allows are made."""
        return self._iterations_done()
