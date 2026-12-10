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
import copy
import math
import time
from datetime import timedelta
from collections.abc import MutableSet
from typing import Any, Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Protocol, Set, Tuple

from metagen.framework import Domain, Solution
from metagen.framework.rng import get_rng
from metagen.metaheuristics._parameters import require_integer


# Strain Properties
class SolutionKeys:
    """
    A set of solutions kept by their key (:py:meth:`~metagen.framework.Solution._key`)
    rather than whole: it answers whether a solution is in it, counts them, and adds and
    removes them, with the equality of solutions, but holds no solution. It is never
    iterated, so the order of its keys does not matter.
    """
    # The recovered, the dead and the isolated of a pandemic were kept as whole solutions
    # and only ever asked whether one was there and how many: the isolated alone, which
    # are only counted, were most of the memory of a run, and every question rebuilt the
    # hash of the solution (E-03, metagen-auditoria/auditoria-independiente-2026-11/eficiencia.md).

    def __init__(self) -> None:
        self._keys: Set[Tuple[Any, ...]] = set()

    def __contains__(self, item: object) -> bool:
        return isinstance(item, Solution) and item._key() in self._keys

    def __len__(self) -> int:
        return len(self._keys)

    def holds(self, key: Tuple[Any, ...]) -> bool:
        """Whether the solution with this key is in the set."""
        return key in self._keys

    def add(self, item: Solution) -> None:
        """Add a solution, by its key."""
        self._keys.add(item._key())

    def discard(self, item: Solution) -> None:
        """Remove a solution, by its key, if it is in the set."""
        self._keys.discard(item._key())

    def update(self, items: Iterable[Solution]) -> None:
        """Add every solution of ``items``, by its key."""
        self._keys.update(item._key() for item in items)

    def difference_update(self, other: "SolutionKeys") -> None:
        """Remove every key that is also in ``other``."""
        self._keys -= other._keys

    def keys(self) -> Set[Tuple[Any, ...]]:
        """The keys of the solutions in the set, as a new set."""
        return set(self._keys)

    def add_key(self, key: Tuple[Any, ...]) -> None:
        """Add the solution with this key."""
        self._keys.add(key)

    def discard_key(self, key: Tuple[Any, ...]) -> None:
        """Remove the solution with this key, if it is in the set."""
        self._keys.discard(key)


class SolutionSet(MutableSet[Solution]):
    """
    A set of solutions that iterates in insertion order.

    CVOA keeps its populations in sets, to drop repeated individuals as the paper
    recommends, and iterates them to spread the disease. A plain set iterates in
    hash order, and the hash of a Solution depends on the hashes of its variable
    names, which Python randomizes on every interpreter start (PEP 456), so the same
    seed would give a different pandemic in every process. Backed by a dict, this
    keeps the deduplication and makes the order follow the draws alone.
    """
    # F-29: with plain sets the same seed gave a different pandemic in every process.

    def __init__(self, iterable: Iterable[Solution] = ()) -> None:
        self._items: Dict[Solution, None] = dict.fromkeys(iterable)

    def __contains__(self, item: object) -> bool:
        return item in self._items

    def __iter__(self) -> Iterator[Solution]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def add(self, item: Solution) -> None:
        """Add a solution at the end of the order, unless it is already in the set."""
        self._items.setdefault(item, None)

    def discard(self, item: Solution) -> None:
        """Remove a solution, if it is in the set."""
        self._items.pop(item, None)

    def update(self, items: Iterable[Solution]) -> None:
        """Add every solution of ``items``, in their order."""
        for item in items:
            self.add(item)

    def difference_update(self, items: Iterable[Solution]) -> None:
        """Remove every solution of ``items`` that is in the set."""
        for item in items:
            self.discard(item)

    def __repr__(self) -> str:
        return "{" + ", ".join(str(item) for item in self._items) + "}" if self._items else "set()"


class StrainProperties(NamedTuple):
    """
    The parameters of one strain. The defaults are the ones the paper fixes in its
    "Suggested parameters setup" section, from the epidemiology of COVID-19. With
    them a pandemic spends twenty-two of its thirty iterations under social
    distancing, which is the phase in which it dies out.

    Every newly infected individual is evaluated, and until social distancing the
    population of a strain grows geometrically, so with these defaults a pandemic over a
    continuous domain evaluates a great many solutions. With a fitness function that takes
    long, such as one that trains a model, bound it with the ``max_evaluations`` or the
    ``timeout`` of its launcher.

    :param strain_id: The name of the strain, used in the logs and in the reports.
    :param pandemic_duration: Iterations the strain runs, defaults to 30. None sets no limit:
        the strain runs until the budget of the pandemic is spent, so its launcher asks for
        ``max_evaluations`` or ``timeout``, or until it goes a thousand iterations in a row
        without a new infection, which happens when a small domain has no one left to infect.
    :param spreading_rate: The most individuals an ordinary carrier infects per iteration,
        defaults to 5.
    :param min_superspreading_rate: The fewest individuals a superspreader infects, defaults to 6.
    :param max_superspreading_rate: The most individuals a superspreader infects, defaults to 15.
    :param social_distancing: The iteration from which isolation applies and every contagion
        is at distance one, defaults to 7.
    :param p_isolation: The probability that an individual isolates once social distancing is
        on, defaults to 0.7.
    :param p_travel: The probability that a carrier travels, which lets its infections change
        more than one variable, defaults to 0.1.
    :param p_re_infection: The probability that a recovered individual is infected again,
        defaults to 0.02.
    :param p_superspreader: The share of the carriers that superspread, defaults to 0.1.
    :param p_die: The share of the carriers that die, defaults to 0.05.
    :param max_iterations_without_improvement: Iterations the strain may spend without
        improving before it stops. None, the default, runs the whole ``pandemic_duration``.
    :param infection_alteration_limit: How far an infection moves each variable it
        changes: a ``RelativeAlteration`` (a fraction of each variable's own range), a
        plain number (an absolute amount) or None, which redraws the variable over its
        whole domain. A binary variable flips either way.
    """
    # F-28: three defaults used to differ from the paper's (pandemic_duration 10,
    # p_isolation 0.5, p_re_infection 0.001), which left three iterations under social
    # distancing instead of twenty-two, so the pandemic never reached that phase.
    strain_id: str = "Strain#1"
    pandemic_duration: Optional[int] = 30
    spreading_rate: int = 5
    min_superspreading_rate: int = 6
    max_superspreading_rate: int = 15
    social_distancing: int = 7
    p_isolation: float = 0.7
    p_travel: float = 0.1
    p_re_infection: float = 0.02
    p_superspreader: float = 0.1
    p_die: float = 0.05
    # Iterations the strain may spend without improving before it gives up. None,
    # the default, means it does not give up early and runs its whole
    # pandemic_duration. Added with F-23; last on purpose, so that any existing
    # positional construction keeps working.
    max_iterations_without_improvement: Optional[int] = None
    # How far an infection moves each variable it changes. Last, like the field
    # above, so that positional constructions keep working.
    infection_alteration_limit: Any = None


# StrainProperties keeps the setup the paper suggests (F-28); this is another setup next to it.
# Configuration 227 of the sweep of metagen-preproduction, with no limit on the pandemic: the
# one that generalized to the problems left out, and what the number of strains costs, in
# metagen-auditoria/mediciones/comparativa/INFORME.md (jobs 5590512 and 5590513).
def tuning_strains(n: int = 2) -> List[StrainProperties]:
    """
    The strains of a pandemic set up to tune the hyperparameters of a model, where every
    evaluation is expensive and the budget is of tens or hundreds of them.

    Carriers infect few individuals, so the pandemic stays small and runs for many
    iterations, and most of them travel, which lets an infection change several variables
    at once. The strains have no limit of iterations (``pandemic_duration`` is None): the
    budget of the launcher, ``max_evaluations`` or ``timeout``, is what stops them, and it is
    shared by all of them. The strains are meant for :py:class:`~metagen.metaheuristics.CVOA`,
    the class the launchers run by default.

    :param n: How many strains, defaults to 2. They are alike but for their name.
    :type n: int, optional
    :return: The strains, for ``cvoa_launcher`` or ``distributed_cvoa_launcher``.
    :rtype: List[StrainProperties]
    :raises ValueError: If ``n`` is not a positive integer.

    **Code example**

    .. code-block:: python

        from metagen.framework import Domain, Solution
        from metagen.metaheuristics import cvoa_launcher, tuning_strains

        domain = Domain()
        domain.define_real("x", -5.0, 5.0)

        def fitness_function(solution: Solution) -> float:
            return solution["x"] ** 2

        optimal_solution = cvoa_launcher(tuning_strains(), domain, fitness_function, max_evaluations=100)
    """
    require_integer("n", n, 1)
    return [StrainProperties(strain_id=f"Strain#{i + 1}", pandemic_duration=None, spreading_rate=1,
                             min_superspreading_rate=3, max_superspreading_rate=8, social_distancing=5,
                             p_isolation=0.7023, p_travel=0.8673, p_re_infection=0.1414,
                             p_superspreader=0.0035, p_die=0.2236)
            for i in range(n)]


def require_an_end(strains: Iterable[StrainProperties], max_evaluations: Optional[int],
                   timeout: Optional[float]) -> None:
    """
    Check that something stops the pandemic: a strain with no ``pandemic_duration`` needs a
    budget.

    :param strains: The strains taking part in the pandemic.
    :type strains: Iterable[StrainProperties]
    :param max_evaluations: The most evaluations the pandemic may make, or None.
    :type max_evaluations: int or None
    :param timeout: The most seconds the pandemic may evaluate for, or None.
    :type timeout: float or None
    :raises ValueError: If a strain has no limit of iterations and the pandemic no budget.
    """
    if max_evaluations is not None or timeout is not None:
        return
    endless = [strain.strain_id for strain in strains if strain.pandemic_duration is None]
    if endless:
        raise ValueError(f"pandemic_duration is None in {', '.join(endless)}, so the pandemic needs a budget: "
                         "give the launcher max_evaluations or timeout")


# Individual state in the pandemic
IndividualState = NamedTuple("IndividualState", [("recovered", bool), ("dead", bool), ("isolated", bool)])


class PandemicBudget:
    """
    The evaluations and the seconds a whole pandemic may spend, shared by all its strains.
    It holds no lock: the state that owns it does.

    :param max_evaluations: The most evaluations of the fitness function, or None.
    :type max_evaluations: int or None
    :param timeout: The most seconds from its creation, or None.
    :type timeout: float or None
    """
    # A pandemic over a continuous domain evaluates tens of thousands of solutions per
    # iteration with the default properties, so a budget checked between iterations, as
    # Metaheuristic.run does, could overrun by hours with a fitness function that trains a
    # model: this one is checked before every evaluation (F-76, Y-12 of the independent audit).

    def __init__(self, max_evaluations: Optional[int] = None, timeout: Optional[float] = None) -> None:
        self.max_evaluations = max_evaluations
        self.deadline = None if timeout is None else time.monotonic() + timeout
        self.evaluations = 0

    def limited(self) -> bool:
        """Whether there is a budget at all."""
        return self.max_evaluations is not None or self.deadline is not None

    def spent(self) -> bool:
        """Whether the pandemic has spent its evaluations or its seconds."""
        return ((self.max_evaluations is not None and self.evaluations >= self.max_evaluations)
                or (self.deadline is not None and time.monotonic() >= self.deadline))

    def take(self) -> bool:
        """Count one evaluation, if the budget allows it; say whether it did."""
        if self.spent():
            return False
        self.evaluations += 1
        return True


class BudgetedFitness:
    """
    The fitness function of a pandemic with a budget: it evaluates while the shared state
    allows one more evaluation, and from then on gives infinity without calling the
    function, so that what is left of the iteration costs nothing and no solution it
    touches competes for the best. The strains stop at the end of that iteration.

    :param function: The fitness function.
    :type function: Callable[[Solution], float]
    :param state: The state the strains share, which keeps the budget.
    :type state: PandemicState
    """

    def __init__(self, function: Callable[[Solution], float], state: "PandemicState") -> None:
        self.function = function
        self.state = state
        self.spent = False
        self.__qualname__ = getattr(function, "__qualname__", type(self).__name__)

    def __call__(self, solution: Solution) -> float:
        """
        Evaluate a solution if the budget allows one more evaluation; once it does not, give
        infinity without calling the fitness function.

        :param solution: The solution to evaluate.
        :type solution: Solution
        :return: The fitness of the solution, or infinity once the budget is spent.
        :rtype: float
        """
        # Once spent, always spent: a copy on a worker of Ray asks the state no more.
        if self.spent:
            return math.inf
        # Decided by what the state answered this call, not by the flag: the strains in
        # threads share this object, and a strain that took the last evaluation read the
        # flag another had just set and returned infinity without evaluating, so a budget
        # of 1000 made 999 (F-80).
        if not self.state.take_evaluation():
            self.spent = True
            return math.inf
        return self.function(solution)


class PandemicRecord:
    """
    The state every strain of a pandemic shares: the recovered, the dead, the isolated,
    the best individual and the budget. :py:class:`LocalPandemicState` holds it under a
    lock for the strains that run as threads, and the ``RemotePandemicState`` actor holds
    it for the strains that run on Ray; the logic is this one.

    :param initial_individual: The best individual until a strain finds a better one.
    :type initial_individual: Solution
    :param max_evaluations: The most evaluations the pandemic may make; None sets no limit.
    :type max_evaluations: int or None
    :param timeout: The most seconds the pandemic may evaluate for; None sets no limit.
    :type timeout: float or None
    """
    # Written twice, once per class, with the comments of F-45 and of the discard in both
    # (O-07 and OF-09 of the independent audit).

    def __init__(self, initial_individual: Solution, max_evaluations: Optional[int] = None,
                 timeout: Optional[float] = None):
        self.budget = PandemicBudget(max_evaluations, timeout)
        self.recovered: SolutionKeys = SolutionKeys()
        self.deaths: SolutionKeys = SolutionKeys()
        self.isolated: SolutionKeys = SolutionKeys()
        self.best_individual_found: bool = False
        self.best_individual: Solution = initial_individual

    def get_individual_state(self, individual: Solution) -> IndividualState:
        """
        Whether an individual is recovered, dead and isolated.

        :param individual: The individual to look up.
        :type individual: Solution
        :return: The three flags of the individual.
        :rtype: IndividualState
        """
        # The key once, not a hash per set (E-03).
        key = individual._key()
        return IndividualState(self.recovered.holds(key), self.deaths.holds(key), self.isolated.holds(key))

    def get_recovered_len(self) -> int:
        """The number of recovered individuals."""
        return len(self.recovered)

    def get_infected_again(self, individual: Solution) -> None:
        """Take an individual out of the recovered, so that it can be infected again; nothing
        happens if it is not among them."""
        # Several strains or tasks can infect the same recovered point again at once: each
        # read it as recovered before the other took it out, and remove() raised KeyError.
        self.recovered.discard(individual)

    def update_deaths(self, individuals: SolutionSet) -> None:
        """Count every individual of ``individuals`` as dead."""
        self.deaths.update(individuals)

    def update_recovered_with_deaths(self) -> None:
        """Take the dead out of the recovered."""
        self.recovered.difference_update(self.deaths)

    def recover_if_not_dead(self, individual: Solution) -> None:
        """Count an individual as recovered, unless it is dead."""
        if individual not in self.deaths:
            self.recovered.add(individual)

    def isolate(self, individual: Solution) -> None:
        """
        Count an individual as isolated. It does not join the recovered, so the point
        stays open to be infected again.
        """
        # F-45: sending it to the recovered was measured to search worse on binary
        # domains. The set used to demand a state no individual can have, so it never
        # held anyone.
        self.isolated.add(individual)

    def update_best_individual(self, individual: Solution) -> Solution:
        """Take an individual as the best if it is better, and give back the best."""
        # Only if it is better: a strain decides it is from the best it last saw, and
        # another may have found a better one since (E-09).
        if individual.get_fitness() < self.best_individual.get_fitness():
            self.best_individual_found = True
            self.best_individual = individual
        return self.best_individual

    def get_best_individual(self) -> Solution:
        """The best individual of the pandemic so far."""
        return self.best_individual

    def get_pandemic_report(self) -> Dict[str, Any]:
        """
        How many individuals are recovered, dead and isolated, and the best individual.

        :return: A dictionary with the keys ``recovered``, ``deaths``, ``isolated`` and
            ``best_individual``.
        :rtype: Dict[str, Any]
        """
        return {
            "recovered": len(self.recovered),
            "deaths": len(self.deaths),
            "isolated": len(self.isolated),
            "best_individual": self.best_individual
        }

    def take_evaluation(self) -> bool:
        """Count one evaluation, if the budget allows it; say whether it did."""
        return self.budget.take()

    def budget_spent(self) -> bool:
        """Whether the pandemic has spent its evaluations or its seconds."""
        return self.budget.spent()

    def budget_limited(self) -> bool:
        """Whether the pandemic has a budget at all."""
        return self.budget.limited()


def pandemic_report(results: Iterable[Tuple[str, Solution]], best: Solution, report: Dict[str, Any],
                    elapsed: timedelta) -> str:
    """
    What the launchers log at the end of a pandemic: the best individual of every strain,
    the best of all, the report of the shared state and the time it took.

    :param results: The identifier of each strain and the best individual it returned.
    :type results: Iterable[Tuple[str, Solution]]
    :param best: The best individual of the pandemic.
    :type best: Solution
    :param report: What :py:meth:`PandemicRecord.get_pandemic_report` gives.
    :type report: Dict[str, Any]
    :param elapsed: How long the strains ran.
    :type elapsed: timedelta
    :return: The text to log.
    :rtype: str
    """
    # The same twelve lines were in both launchers (O-07 and OF-09 of the independent audit).
    return ("\n********** Results by strain **********\n"
            + "\n".join(f"[{strain_id}] Best individual: {result}" for strain_id, result in results)
            + "\n\n********** Best result **********\n"
            + f"Best individual: {best}\n"
            + "\n********** Pandemic report **********\n"
            + f"Pandemic report: {report}\n"
            + "\n********** Performance **********\n"
            + f"Execution time: {elapsed}\n")


class PandemicState(Protocol):
    """
    What a strain asks of the state every strain shares: the recovered, the dead,
    the isolated and the best individual of the whole pandemic.

    LocalPandemicState implements it directly, under a lock, for the strains that
    run as threads; RemotePandemicStateProxy implements it for the strains that run
    on Ray, each call a synchronous call to the RemotePandemicState actor. The strain
    talks to either through this interface and does not know which one it holds.
    """
    # A-09: the interface that let the two CVOA twins become one class.

    def get_individual_state(self, individual: Solution) -> IndividualState:
        """Whether an individual is recovered, dead and isolated."""
        ...

    def get_recovered_len(self) -> int:
        """The number of recovered individuals."""
        ...

    def get_infected_again(self, individual: Solution) -> None:
        """Take an individual out of the recovered, so that it can be infected again."""
        ...

    def update_deaths(self, individuals: SolutionSet) -> None:
        """Count every individual of ``individuals`` as dead."""
        ...

    def update_recovered_with_deaths(self) -> None:
        """Take the dead out of the recovered."""
        ...

    def recover_if_not_dead(self, individual: Solution) -> None:
        """Count an individual as recovered, unless it is dead."""
        ...

    def isolate(self, individual: Solution) -> None:
        """Count an individual as isolated."""
        ...

    def update_best_individual(self, individual: Solution) -> None:
        """Take an individual as the best of the pandemic if it is better than the current best."""
        ...

    def get_best_individual(self) -> Solution:
        """The best individual of the pandemic so far."""
        ...

    def get_pandemic_report(self) -> Dict[str, Any]:
        """How many individuals are recovered, dead and isolated, and the best individual."""
        ...

    def take_evaluation(self) -> bool:
        """Count one evaluation, if the budget allows it; say whether it did."""
        ...

    def budget_spent(self) -> bool:
        """Whether the pandemic has spent its evaluations or its seconds."""
        ...

    def flush(self) -> None:
        """Send to the shared state any write not sent yet."""
        ...



def compute_n_infected_travel_distance(domain: Domain, strain_properties: StrainProperties, carrier: Solution,
                                       superspreaders: SolutionSet) -> Tuple[int, int]:
    """
    How many individuals a carrier infects in an iteration, and how many variables each
    infection changes.

    A superspreader infects between ``min_superspreading_rate`` and
    ``max_superspreading_rate`` individuals and any other carrier between 0 and
    ``spreading_rate``, both ends included. With probability ``p_travel`` the carrier
    travels, and the distance is drawn between 0 and the number of variables of the domain,
    both included; otherwise it is 1.

    :param domain: The problem domain.
    :type domain: Domain
    :param strain_properties: The parameters of the strain.
    :type strain_properties: StrainProperties
    :param carrier: The individual that infects.
    :type carrier: Solution
    :param superspreaders: The superspreaders of the iteration.
    :type superspreaders: SolutionSet
    :return: The number of individuals to infect and the travel distance.
    :rtype: Tuple[int, int]
    """
    # ** 1. Determine the number of infections. **
    if carrier in superspreaders:
        # If the current individual is superspreader the number of infected ones will be in
        # [min_superspreading_rate, max_superspreading_rate]
        n_infected = get_rng().randint(strain_properties.min_superspreading_rate,
                                    strain_properties.max_superspreading_rate)
    else:
        # If the current individual is common the number of infected ones will be in
        # [0, spreading_rate]
        n_infected = get_rng().randint(0, strain_properties.spreading_rate)

    # ** 2. Determine the travel distance. **
    if get_rng().random() < strain_properties.p_travel:
        # If the current individual is a traveler, the travel distance will be in
        # (0, number of variable defined in the problem)
        travel_distance = get_rng().randint(0, len(domain.get_core().variable_list()))
    else:
        # Otherwise the travel distance will be 1.
        travel_distance = 1

    return n_infected, travel_distance


def infect(individual: Solution, fitness_function: Callable[[Solution], float], travel_distance: int,
           alteration_limit: Any = None, evaluate: bool = True) -> Solution:
    """ The individual infects another one located at a specific distance from it.

    :param travel_distance: How many variables the infection changes.
    :param alteration_limit: How far each of them moves, as in
        :py:meth:`~metagen.framework.Solution.mutate`.
    :param evaluate: Whether to evaluate the newly infected individual. Without it, its
        fitness is left unknown, as infinite, for whoever admits it to evaluate it.

    :returns: The newly infected individual.
    :rtype: :py:class:`~metagen.framework.Solution`
    """
    infected = copy.deepcopy(individual)
    infected.mutate(travel_distance, alteration_limit)
    if evaluate:
        infected.evaluate(fitness_function)
    else:
        infected.set_fitness(math.inf)
    return infected
