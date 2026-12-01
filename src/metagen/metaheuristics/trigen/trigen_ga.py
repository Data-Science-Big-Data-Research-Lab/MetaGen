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
from __future__ import annotations

import numbers
from typing import Any, Dict, List, Optional, Sequence, Tuple, cast

from metagen.framework import Solution
from metagen.framework.rng import get_rng
from metagen.metaheuristics.base import Metaheuristic
from metagen.metaheuristics.genetic.genetic_tools import GASolution
from metagen.metaheuristics.trigen.fitness import TriclusterFitness
from metagen.metaheuristics.trigen.population import DataHierarchy, Sizes, exact_floor, initial_population
from metagen.metaheuristics.trigen.shape import CubeShape, Shape
from metagen.triclustering import Tricluster


def select_by_groups(population: Sequence[Solution], count: int) -> List[Solution]:
    """
    TriGen's selection: every individual falls at random into one of three groups (two if
    the population has two or fewer), the best of each group is selected, and then, until
    there are ``count``, the best left in a group drawn at random among those that still
    have someone. So the best of the population is always selected, and at least one per
    group, which can make more than ``count``.

    :param population: The population, evaluated.
    :type population: Sequence[Solution]
    :param count: How many to select.
    :type count: int
    :return: The individuals selected, the best of each group first.
    :rtype: List[Solution]
    """
    group_count = 2 if len(population) <= 2 else 3
    groups: List[List[Solution]] = [[] for _ in range(group_count)]
    for individual in population:
        groups[get_rng().randrange(group_count)].append(individual)
    remaining = [sorted(group, key=Solution.get_fitness) for group in groups if group]
    selected = [group.pop(0) for group in remaining]
    while len(selected) < count:
        group = get_rng().choice([group for group in remaining if group])
        selected.append(group.pop(0))
    return selected


class TriGenGA(Metaheuristic):
    """
    One search of TriGen: a genetic algorithm that finds one tricluster of a cube.
    :py:class:`~metagen.metaheuristics.TriGen` runs one per tricluster.

    - **The initial population** comes from :py:func:`initial_population`: scattered
      triclusters and blocks of consecutive positions, and, after the first search,
      triclusters drawn from the least explored coordinates of the data hierarchy.
    - **Each generation** selects ``floor(selection_rate · population_size)`` individuals
      by groups (:py:func:`select_by_groups`), which pass on untouched and are the only
      parents; breeds the rest of the population from pairs of distinct parents, crossing
      the genes, the conditions and the times each at one point; mutates each child, with
      probability ``mutation_probability``, by one step in one of its three dimensions
      (adding, removing or changing one coordinate); and evaluates the children. A child
      equal to an individual already evaluated in the search takes its fitness without
      being evaluated again: the triclusters found before the search do not change during it.
    - **It stops** after ``generations`` generations.

    The best triclusters it evaluates, one more than the triclusters found before it, are
    kept in :py:attr:`evaluated`, with their fitness, so that TriGen can take the best one
    that does not repeat a tricluster already found.

    :param fitness: The fitness, with the cube and the triclusters already found.
    :type fitness: TriclusterFitness
    :param sizes: The smallest and largest number of genes, conditions and times.
    :type sizes: Sizes
    :param hierarchy: The data hierarchy of the triclusters already found.
    :type hierarchy: DataHierarchy
    :param first: Whether this is the first search.
    :type first: bool
    :param population_size: The size of the population, at least 4, defaults to 200.
    :type population_size: int, optional
    :param generations: The number of generations, defaults to 50.
    :type generations: int, optional
    :param random_fraction: The share of the initial population drawn without the hierarchy
        after the first search, defaults to 0.2.
    :type random_fraction: float, optional
    :param selection_rate: The share of the population selected each generation, defaults
        to 0.5; it has to select at least 2 and leave at least 1 to breed.
    :type selection_rate: float, optional
    :param mutation_probability: The probability that a child mutates, defaults to 0.1.
    :type mutation_probability: float, optional
    :param seed: Seed for MetaGen's generators, defaults to None.
    :type seed: int or None, optional
    :param checkpoint: File the run saves its state to; see
        :py:class:`~metagen.metaheuristics.Metaheuristic`.
    :type checkpoint: str or None, optional
    :param checkpoint_every: Iterations between two saves, defaults to 1.
    :type checkpoint_every: int, optional
    :param history: File the run writes its history to; see
        :py:class:`~metagen.metaheuristics.Metaheuristic`.
    :type history: str or None, optional
    :raises ValueError: if a parameter is out of its range.
    """

    def __init__(self, fitness: TriclusterFitness, sizes: Sizes, hierarchy: DataHierarchy, first: bool,
                 population_size: int = 200, generations: int = 50, random_fraction: float = 0.2,
                 selection_rate: float = 0.5, mutation_probability: float = 0.1, seed: Optional[int] = None,
                 checkpoint: Optional[str] = None, checkpoint_every: int = 1, history: Optional[str] = None,
                 form: Optional[Shape] = None) -> None:
        validate(population_size, generations, random_fraction, selection_rate, mutation_probability)
        form = CubeShape() if form is None else form
        super().__init__(form.domain(fitness.cube.shape, sizes), fitness, population_size=population_size,
                         seed=seed, checkpoint=checkpoint, checkpoint_every=checkpoint_every, history=history)
        self.tricluster_fitness = fitness
        #: The shape of the triclusters it searches.
        self.form = form
        self.sizes = sizes
        self.hierarchy = hierarchy
        self.first = first
        self.generations = generations
        self.random_fraction = random_fraction
        self.selection_count = exact_floor(selection_rate, population_size)
        self.mutation_probability = mutation_probability
        #: The best triclusters evaluated, as many as triclusters had been found before
        #: the search plus one, with their fitness, in the order they were first evaluated:
        #: among them is always the best one not found yet. Filled on the driver, from the
        #: population after each step, which holds every individual just evaluated.
        self.evaluated: Dict[Tricluster, float] = {}
        # Every tricluster evaluated was kept, arrays included: 45 MB in 1400 evaluations of
        # a toy cube, gigabytes with the prisms of real data, for _choose, which only needs
        # the best one not found (E-13 and EF-09 of the independent audit).
        self._keep = len(fitness.found) + 1
        # The fitness of every individual evaluated in the search, by the values of its
        # variables: a child that repeats one is not evaluated again, which was 11 % of the
        # evaluations on a small cube (E-13). Small: a key is a tuple of numbers.
        self._values: Dict[Tuple[Any, ...], float] = {}
        # The population of the last step, to tell its individuals from the new ones.
        self._previous: List[Solution] = []

    def _solution(self, tricluster: Tricluster) -> Solution:
        return self.form.to_solution(tricluster, self.domain)

    def initialize(self, num_solutions: int = 10) -> Tuple[List[Solution], Solution]:
        """
        The initial population, evaluated.

        :param num_solutions: Its size.
        :type num_solutions: int
        :return: The population and its best individual.
        :rtype: Tuple[List[Solution], Solution]
        """
        population = [self._solution(tricluster) for tricluster in
                      initial_population(self.tricluster_fitness.cube.shape, self.sizes, self.hierarchy, self.first,
                                         num_solutions, self.random_fraction, form=self.form)]
        for individual in population:
            individual.evaluate(self.fitness_function)
        return population, min(population, key=Solution.get_fitness)

    def iterate(self, solutions: List[Solution]) -> Tuple[List[Solution], Solution]:
        """
        One generation: selection by groups, crossover of the selected, mutation and
        evaluation of the children.

        :param solutions: The current population, evaluated.
        :type solutions: List[Solution]
        :return: The next population and its best individual.
        :rtype: Tuple[List[Solution], Solution]
        """
        selected = select_by_groups(solutions, self.selection_count)
        wanted = len(solutions) - len(selected)
        children: List[Solution] = []
        bred: Dict[Tuple[Any, ...], float] = {}
        while len(children) < wanted:
            father, mother = get_rng().sample(selected, 2)
            # With an odd number to breed, the last pair gives one child.
            for child in cast(GASolution, father).crossover(cast(GASolution, mother))[:wanted - len(children)]:
                if get_rng().random() < self.mutation_probability:
                    child.mutate(alterations_number=1, alteration_limit=1)
                # The fitness draws nothing, so a child that takes a value already known leaves
                # the search as it was. Written here only for the children of this step: what
                # persists is filled in post_iteration, on the driver (F-40).
                key = child._key()
                known = self._values.get(key, bred.get(key))
                if known is None:
                    child.evaluate(self.fitness_function)
                    bred[key] = child.get_fitness()
                else:
                    child.set_fitness(known)
                children.append(child)
        population = selected + children
        return population, min(population, key=Solution.get_fitness)

    def _initialize(self) -> Tuple[List[Solution], Solution]:
        # A new run starts a new record; a resumed one does not come through here.
        self.evaluated, self._values, self._previous = {}, {}, []
        result = super()._initialize()
        self._record(self.current_solutions)
        return result

    def post_iteration(self) -> None:
        """Record the children of the generation, then do what every metaheuristic does."""
        self._record(self.current_solutions)
        super().post_iteration()

    def _record(self, population: Sequence[Solution]) -> None:
        # Only the new individuals: the selected pass on untouched and were recorded when
        # they were bred. Decoding the whole population every generation was a tenth of a
        # search of prisms (EF-10 of the independent audit).
        previous = {id(individual) for individual in self._previous}
        for individual in population:
            if id(individual) in previous:
                continue
            value = individual.get_fitness()
            self._values.setdefault(individual._key(), value)
            self._keep_if_among_the_best(individual, value)
        self._previous = list(population)

    def _keep_if_among_the_best(self, individual: Solution, value: float) -> None:
        """
        Keep an individual's tricluster in :py:attr:`evaluated` if it is among the best
        ``_keep``, by fitness and then by order of arrival: among them is the best of all
        those evaluated that is not one of the triclusters found before the search, and the
        first evaluated of them if several tie, as when every one was kept.
        """
        if len(self.evaluated) >= self._keep and value >= max(self.evaluated.values()):
            # Not better than the worst kept, and later than it: decoding it is not needed.
            return
        tricluster = self.form.from_solution(individual)
        if tricluster in self.evaluated:
            return
        self.evaluated[tricluster] = value
        if len(self.evaluated) > self._keep:
            # The worst, and the latest of the worst: the one that would come last.
            worst = max(enumerate(self.evaluated.items()), key=lambda item: (item[1][1], item[0]))[1][0]
            del self.evaluated[worst]

    def stopping_criterion(self) -> bool:
        """
        Check if the search should stop: when it has run its number of generations.

        :return: True if the current iteration has reached ``generations``, False otherwise.
        :rtype: bool
        """
        return self.current_iteration >= self.generations


def require_integer(name: str, value: Any) -> None:
    """
    Check that a count is an integer: a float such as 10.5 would fail later, or be rounded
    without a word.

    :raises ValueError: if it is not.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{name} must be an integer, not {value!r}.")


def validate(population_size: int, generations: int, random_fraction: float, selection_rate: float,
             mutation_probability: float) -> None:
    """
    Check the parameters of a search: a population of at least 4, at least one
    generation, the three rates in ``[0, 1]``, and a selection of at least 2 that leaves at
    least 1 to breed. With 3 groups the selection takes at least 3, so a population of 3
    would have no children.

    :raises ValueError: if a parameter is out of its range.
    """
    require_integer("population_size", population_size)
    require_integer("generations", generations)
    if population_size < 4:
        raise ValueError(f"TriGen needs a population of at least 4, not {population_size}.")
    if generations < 1:
        raise ValueError(f"TriGen needs at least one generation, not {generations}.")
    for name, rate in (("random_fraction", random_fraction), ("selection_rate", selection_rate),
                       ("mutation_probability", mutation_probability)):
        if not 0.0 <= rate <= 1.0:
            raise ValueError(f"{name} must be in [0, 1], not {rate}.")
    selected = exact_floor(selection_rate, population_size)
    if not 2 <= selected <= population_size - 1:
        raise ValueError(f"selection_rate {selection_rate} selects {selected} of {population_size}: it has to "
                         f"select at least 2 and leave at least 1 to breed.")
