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
from copy import deepcopy
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, cast

import numpy as np

from metagen.framework import Domain, Solution
from metagen.framework.rng import get_numpy_rng
from metagen.metaheuristics._parameters import require_integer
from metagen.metaheuristics.base import Metaheuristic
from metagen.metaheuristics.gp.acquisition import LogExpectedImprovement, maximize
from metagen.metaheuristics.gp.encoding import Layout, _resolve
from metagen.metaheuristics.gp.regressor import GaussianProcessRegressor, fit_regressor, standardize
from metagen.metaheuristics.racing import Racing
from metagen.metaheuristics.tools import solution_class


def _one_blas_thread() -> AbstractContextManager:
    """
    A context in which NumPy's BLAS runs on one thread.

    The fit and the search of the acquisition make thousands of operations on matrices of a few
    dozen rows, where a BLAS that spreads each one over several threads spends its time
    synchronizing them.
    """
    # Measured on a Mac with OpenBLAS (3 threads): 100 evaluations on a function of two variables
    # took 59.6 s, and 1.1 s on one thread. Optuna sets OPENBLAS_NUM_THREADS for its optimizer,
    # which OpenBLAS reads only when it is loaded. threadpoolctl is a dependency of the package
    # since F-85: it was optional, and a run without it gave the same results between 8 and 54
    # times slower, with no warning. Imported here so that importing the package does not pay
    # for it (O-14).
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

    It starts from ``population_size`` solutions drawn at random. Then, every iteration, it
    fits a Gaussian process to every solution evaluated so far and evaluates the one solution
    that maximizes the logarithm of the expected improvement over the best:

    - **The domain becomes a unit cube**, one dimension per number and category, groups and
      structures included. A number with a step or an integer is searched on its grid, and on
      a logarithmic scale if its definition says so; a category is one dimension compared by
      whether two solutions share it; a subset is one dimension per element, in or out, and
      only sizes its definition allows are proposed. A dynamic structure adds its length and
      one set of dimensions per position it may hold. A conditional variable whose condition
      does not hold, and a position past the length of a structure, take a fixed value, so
      that two solutions that both leave it out do not differ on it.
    - **The model** is a Matérn 5/2 kernel with one length scale per dimension, its
      parameters fitted by maximizing the marginal likelihood, as the Gaussian process sampler
      of Optuna does.
    - **The next solution** comes from local searches started from the best of 2048 points of
      a Sobol sequence, from the best solution and from points drawn among the rest by their
      score: gradient ascent on the continuous dimensions and a search on each discrete one,
      where a subset of a fixed size moves by swapping one of its elements for one left out.
    - A permutation has no place in the cube: the next solution takes the one of the best
      solution, moved by one swap.

    A run costs ``population_size + max_iterations`` evaluations. Fitting the process grows
    with the cube of the number of solutions evaluated, so each iteration costs more than the
    one before. Under the global distribution model an iteration fits one process to every
    solution evaluated and proposes one solution per slice, each one with those proposed
    before it taken as evaluated at the best value so far (a constant liar), so that they
    differ; the slices evaluate them, and an iteration costs as many evaluations as there are
    slices.

    :param domain: The problem domain that defines the solution space
    :type domain: Domain
    :param fitness_function: Function to evaluate solutions
    :type fitness_function: Callable[[Solution], float]
    :param max_iterations: Iterations to run, one evaluation each, defaults to 100. With
        ``max_evaluations`` and no value, the iterations the budget buys after the random
        start; with ``timeout`` alone, 100
    :type max_iterations: int or None, optional
    :param population_size: Random solutions evaluated to start with, defaults to 10
    :type population_size: int, optional
    :param n_preliminary_samples: Points of the Sobol sequence scored before the local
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
    # A port of the GPSampler of Optuna 5.1.0 (optuna/samplers/_gp/sampler.py, MIT License,
    # Copyright (c) 2018 Preferred Networks, Inc.; its license is in __init__.py) to NumPy
    # and SciPy, without PyTorch: same
    # kernel, priors, standardization, acquisition and optimizer of the acquisition, checked
    # against it on the same data (metagen-auditoria/mediciones/comparativa). It fits from every
    # kernel parameter at one each iteration, where Optuna starts from the previous fit: that
    # previous fit would be state written in iterate(), which Ray runs on a copy (F-40).
    # Not ported: constraints, several objectives and trials running in parallel.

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
        self.layout = Layout(domain)
        # The point of each solution evaluated, read once: a cache and not state, keyed by
        # identity with the solution to tell a reused id apart, as KernelTPE keeps its parts.
        self._points: Dict[int, Tuple[Solution, np.ndarray]] = {}

    def _reset_run_state(self) -> None:
        super()._reset_run_state()
        self._points = {}

    def _worker_copy(self) -> "GaussianProcessSearch":
        worker = cast(GaussianProcessSearch, super()._worker_copy())
        worker._points = {}
        return worker

    def _point(self, solution: Solution) -> np.ndarray:
        points = self.__dict__.setdefault("_points", {})
        entry = points.get(id(solution))
        if entry is None or entry[0] is not solution:
            entry = (solution, self.layout.encode(solution))
            points[id(solution)] = entry
        return entry[1]

    def iterate(self, solutions: List[Solution]) -> Tuple[List[Solution], Solution]:
        """
        Fit a Gaussian process to every solution evaluated so far, evaluate the solution that
        maximizes the logarithm of the expected improvement and add it to them.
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
        # A batch for the global distribution model (A-14): every slice fitted a process to its
        # share of the history, with the best of that share as its threshold. The pending
        # solutions take the best value seen, the constant liar of Ginsbourger et al. (2010);
        # the kernel is not fitted again for them, only the posterior is worked out. With one
        # solution this is the sequential proposal, draw for draw.
        points = np.array([self._point(solution) for solution in history]).reshape(len(history),
                                                                                    self.layout.dimension)
        # Everything minimizes in MetaGen; the process maximizes, as Optuna's does.
        values = standardize(-np.array([solution.get_fitness() for solution in history], dtype=float))
        regressor = fit_regressor(points, values, self.layout.is_categorical, self.deterministic_objective)
        best = int(np.argmax(values))
        incumbent = history[int(np.argmin([solution.get_fitness() for solution in history]))]
        solution_type = solution_class(self.domain)
        candidates = []
        for number in range(count):
            acquisition = LogExpectedImprovement(regressor, self.layout, float(values[best]))
            point = maximize(acquisition, points[best:best + 1], get_numpy_rng(),
                             n_preliminary_samples=self.n_preliminary_samples, n_local_search=self.n_local_search)
            candidate = self.layout.decode(point, solution_type(self.domain, connector=self.domain.get_connector()))
            for path, _ in self.layout.permutations:
                if not candidate.is_active(cast(str, path[0])):
                    continue
                permutation, chosen = _resolve(candidate, path), _resolve(incumbent, path)
                if permutation is not None and chosen is not None:
                    permutation.set(deepcopy(chosen.get()))
                    permutation.mutate(alteration_limit=1)
            candidates.append(candidate)
            if number + 1 < count:
                regressor = GaussianProcessRegressor(
                    np.vstack([regressor.X, point]), np.append(regressor.y, values[best]), regressor.is_categorical,
                    regressor.inverse_squared_lengthscales, regressor.kernel_scale, regressor.noise_var)
                regressor._cache()
        return candidates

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
