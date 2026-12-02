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
import heapq
import warnings
import math
import threading
from typing import Callable, List, Optional, Tuple

from metagen.framework import Domain
from metagen.framework.solution import Solution
from metagen.logging.metagen_logger import DETAILED_INFO, MetaGenLogger, get_remote_metagen_logger, metagen_logger

from metagen.metaheuristics.base import Metaheuristic
from metagen.metaheuristics.tools import solution_class
from metagen.metaheuristics.cvoa.common_tools import (IndividualState, PandemicState, SolutionSet, StrainProperties,
                                                     compute_n_infected_travel_distance, infect)
from metagen.framework.rng import get_rng

#: The iterations in a row without a new infection after which a strain with no
#: ``pandemic_duration`` is over.
# On a continuous domain the longest run of them in 2000 evaluations was 4 (60 with
# ProbabilisticCVOA), and on one of a hundred points 145 while there was someone to infect.
QUIET_ITERATIONS = 1000


class CVOA(Metaheuristic):
    """

    This class implements the *CVOA* algorithm. It uses the :py:class:`~metagen.framework.Solution` class as an
    abstraction of an individual for the meta-heuristic.

    It solves an optimization problem defined by a :py:class:`~metagen.framework.Domain` object and an
    implementation of a fitness function.

    A :py:class:`~metagen.metaheuristics.CVOA` object is one strain, configured by the
    :py:class:`~metagen.metaheuristics.StrainProperties` it receives.

    Several strains run at once over a shared pandemic state and the best
    :py:class:`~metagen.framework.Solution` of them all is returned. Strains are not run by hand but
    through a launcher: :py:func:`~metagen.metaheuristics.cvoa_launcher`, one
    thread per strain, or
    :py:func:`~metagen.metaheuristics.distributed_cvoa_launcher`, one Ray
    task per strain.

    A strain does not take the options of a run that the other metaheuristics take. The seed
    and the budget of the pandemic, ``seed``, ``max_evaluations`` and ``timeout``, are given to
    the launcher, which shares them among the strains; ``history``, ``checkpoint``,
    ``initial_solutions``, ``racing`` and ``refit`` do not apply to a pandemic.

    :param global_state: The pandemic state every strain shares.
    :param domain: The problem domain.
    :type domain: Domain
    :param fitness_function: The fitness function to minimize.
    :type fitness_function: Callable[[Solution], float]
    :param strain_properties: The parameters of the strain; see
        :py:class:`~metagen.metaheuristics.StrainProperties`.
    :type strain_properties: StrainProperties, optional
    :param update_isolated: Kept for compatibility and ignored: every isolated individual is
        recorded.
    :type update_isolated: bool, optional
    :param log_dir: Directory the TensorBoard logs are written to. None, the default, writes nothing.
    :type log_dir: str or None, optional

    **Code example**

    .. code-block:: python

        from metagen.framework import Domain, Solution
        from metagen.metaheuristics import cvoa_launcher
        from metagen.metaheuristics.cvoa.common_tools import StrainProperties

        domain = Domain()
        domain.define_real("x", -5.0, 5.0)

        def fitness_function(solution: Solution) -> float:
            return solution["x"] ** 2

        # One strain per concurrent thread, each with its own properties.
        strains = [
            StrainProperties(strain_id="Strain1", pandemic_duration=10),
            StrainProperties(strain_id="Strain2", pandemic_duration=10),
        ]
        optimal_solution = cvoa_launcher(strains, domain, fitness_function)
    """

    def __init__(self, global_state: PandemicState, domain: Domain, fitness_function: Callable[[Solution], float],
                 strain_properties: StrainProperties = StrainProperties(), update_isolated: bool = False,
                 log_dir: Optional[str] = None, distributed: bool = False, detailed_info: bool = False):
        """
        :param global_state: The state every strain of the pandemic shares. With
            ``distributed=True`` it may be the handle of the RemotePandemicState actor,
            which is wrapped here.
        :param distributed: Whether the contagion step runs on Ray, one task per CPU
            (default is False: it runs in this thread). This is CVOA's own switch and is
            not handed to Metaheuristic, whose distributed mode splits a population into
            one slice per CPU and is not what a strain does.
        :param detailed_info: Whether the remote logger of a Ray strain reports at the
            DETAILED_INFO level (default is False). Ignored in thread mode, where the
            package logger decides.
        """
        # 1. Initialize the base class. Its own distributed mode stays off: see above.
        super().__init__(domain, fitness_function, log_dir=log_dir)

        # 2. The pandemic global state and the strain properties. On Ray the strain
        # holds a proxy of the actor with the same methods as the local state (A-09).
        self.spread_on_ray: bool = distributed
        if distributed:
            from metagen.metaheuristics.cvoa.ray_tools import RemotePandemicStateProxy
            if not isinstance(global_state, RemotePandemicStateProxy):
                global_state = RemotePandemicStateProxy(global_state)
            self._logger: MetaGenLogger = (get_remote_metagen_logger(DETAILED_INFO) if detailed_info
                                           else get_remote_metagen_logger())
        else:
            self._logger = metagen_logger
        self.global_state: PandemicState = global_state
        self.strain_properties: StrainProperties = strain_properties

        # 3. Auxiliary strain control variables. update_isolated is kept for
        # compatibility and has no effect since F-45: every isolated individual counts.
        self.update_isolated: bool = update_isolated
        self.solution_type: type[Solution] = solution_class(self.domain)

        # 4. Strain control flow variables.

        # 4.1. Logical condition to ctrl the epidemic (main iteration).
        # If True, the iteration continues. When there are no infected individuals, the epidemic finishes.
        self.epidemic: bool = True

        # 4.2. The current iteration. The iteration counter will be initially set to 0.
        self.time: int = 0

        # 4.3. The best solution found by the strain.
        self.best_strain_solution: Solution | None = None
        self.best_strain_solution_found: bool = False

        # Iterations gone by without a new global best. The flag above used to be
        # the stopping condition on its own and was never cleared (F-23).
        self.iterations_without_improvement: int = 0

        # Iterations in a row in which nobody new entered the population.
        self.iterations_without_infections: int = 0

        # 5. Main strain sets: infected, superspreaders and deaths. There used to be a
        # fourth, infected_superspreaders, that only ever received the patient zero and
        # was never read: the superspreaders' role is played by the superspreaders set.
        self.infected: SolutionSet = SolutionSet()
        self.superspreaders: SolutionSet = SolutionSet()
        self.dead: SolutionSet = SolutionSet()

    def _log(self, message: str) -> None:
        """
        Report at the DETAILED_INFO level, prefixed with the strain and, in thread
        mode, the thread; on Ray it goes through the remote logger.
        """
        # A-09: the two former twins differed only in which logger and which prefix.
        if not self._logging():
            return
        if self.spread_on_ray:
            self._logger.detailed_info(f"[{self.strain_properties.strain_id}] {message}")
        else:
            self._logger.detailed_info(f"[{self.strain_properties.strain_id}, {threading.get_ident()}] {message}")

    def _logging(self) -> bool:
        """Whether a message of :py:meth:`_log` would be emitted at all."""
        return self._logger.isEnabledFor(DETAILED_INFO)

    def _best_of_strain(self) -> Solution:
        """
        The best solution the strain has found, once initialized.

        ``best_strain_solution`` is None until ``initialize()`` names the patient zero,
        which is before anything reads it; this narrows it there, the way the base
        class does with ``_best_so_far()``.

        :return: The best solution of the strain.
        :rtype: Solution
        :raises RuntimeError: If read before the strain has a patient zero.
        """
        # P-11: the narrowing that let mypy check every read of the strain's best.
        if self.best_strain_solution is None:
            raise RuntimeError("best_strain_solution is not available yet: initialize() has not run")
        return self.best_strain_solution

    def initialize(self, num_solutions=10) -> Tuple[List[Solution], Solution]:
        """
        Start the strain from its patient zero: one solution drawn at random from the
        domain and evaluated, the first infected individual and the best of the strain.

        :param num_solutions: Not used: a strain always starts from one individual.
        :type num_solutions: int
        :return: The infected population, the patient zero alone, and the best of the strain.
        :rtype: Tuple[List[Solution], Solution]
        """
        # 1. Yield the patient zero (pz).
        pz: Solution = self.solution_type(self.domain, connector=self.domain.get_connector())
        pz.evaluate(self.fitness_function)
        self._log(f"Patient zero: {pz}")

        # 2. Add the patient zero to the strain-specific infected set.
        self.infected.add(pz)

        # 3. The best strain-specific individual will initially be the patient zero.
        self.best_strain_solution = pz

        return list(self.infected), self._best_of_strain()

    def iterate(self, solutions: List[Solution]) -> Tuple[List[Solution], Solution]:
        """
        One step of the pandemic: the strain chooses its superspreaders and its dead, the
        shared state takes the dead and the recovered, every infected individual infects
        new ones, and the newly infected,
        with the best individual of the strain, are the infected population of the next
        step. When nobody is newly infected, the epidemic of the strain ends.

        :param solutions: The infected population.
        :type solutions: List[Solution]
        :return: The new infected population and the best of the strain.
        :rtype: Tuple[List[Solution], Solution]
        """

        # 1. Spreading the disease.

        # 1.1. Before the new propagation, update the strain (superspreader, death) and global (death, recovered) sets.
        self.update_pandemic_global_state()

        # 1.2. Every infected individual infects new ones, in this thread or on Ray.
        new_infected_population: SolutionSet = self.spread()
        self.after_spreading()
        self.iterations_without_infections = 0 if new_infected_population else self.iterations_without_infections + 1

        # 1.3. Then, add the best individual of the strain to the next population.
        new_infected_population.add(self._best_of_strain())

        # 1.4. Update the infected strain population for the next iteration
        self.infected.clear()
        self.infected.update(new_infected_population)

        # 1.5. The newly infected are evaluated: they compete for the best now, so that
        # the last generation of the pandemic counts too (F-57).
        for individual in self.infected:
            self.record_if_best(individual)

        # 2. Stop if no new infected individuals.
        if not self.infected:
            self.epidemic = False
            self._log(f"No new infected individuals at {self.time}")

        # Asked first: the report reads the shared state, a call to the actor on Ray, and
        # it was built every iteration with the logger off (E-05).
        if self._logging():
            self._log(f"Iteration #{self.time} - {self.r0_report(len(new_infected_population))}"
                      f" - Best strain individual: {self.best_strain_solution} , "
                      f"Best global individual: {self.global_state.get_best_individual()} ")

        # 3. Update the elapsed pandemic time.
        # The improvement flag becomes a stagnation count here, and is cleared. Left
        # standing, it ended the strain on the iteration after its first improvement:
        # the strain stopped because it was working (F-23).
        if self.best_strain_solution_found:
            self.iterations_without_improvement = 0
            self.best_strain_solution_found = False
        else:
            self.iterations_without_improvement += 1

        self.time += 1

        return list(self.infected), self._best_of_strain()

    def after_spreading(self) -> None:
        """
        What happens to the carriers once they have infected. Nothing here: their fate
        is settled in update_pandemic_global_state, before they spread. A subclass may
        override it.
        """

    def spread(self) -> SolutionSet:
        """
        The contagion step of one iteration: the population every current carrier
        infects, before the strain's best is added.

        In thread mode it runs infect_from_carrier for each carrier here; on Ray,
        spread_on_ray runs the same function for a share of the carriers in each of one
        task per CPU.

        :return: The newly infected population.
        :rtype: SolutionSet
        """
        # A-09: there used to be three copies of this step, one per way of dispatching it.
        if self.spread_on_ray:
            from metagen.metaheuristics.cvoa.ray_tools import spread_on_ray
            return spread_on_ray(type(self), self.global_state, self.domain, self.fitness_function,
                                 self.strain_properties, self.infected, self.superspreaders, self.time)

        new_infected_population: SolutionSet = SolutionSet()
        for carrier in self.infected:
            # With the budget spent, the carriers left would infect without evaluating: the
            # iteration ends here instead (F-76). Without a budget this asks nothing.
            if self.global_state.budget_spent():
                break
            new_infected_population.update(
                type(self).infect_from_carrier(self.global_state, self.domain, self.fitness_function,
                                               self.strain_properties, carrier, self.superspreaders, self.time))
        return new_infected_population

    @classmethod
    def infect_from_carrier(cls, state: PandemicState, domain: Domain, fitness_function: Callable[[Solution], float],
                            strain_properties: StrainProperties, carrier: Solution, superspreaders: SolutionSet,
                            time: int) -> SolutionSet:
        """
        Everything one carrier does in one iteration: draw how many it infects and how
        far, then infect. A function of its arguments alone, so that a Ray task can run
        it on a copy of the class; the class is what carries the strain's rules, since
        a subclass may change what isolation or admission mean.

        :return: The individuals this carrier infected that enter the next population.
        :rtype: SolutionSet
        """
        # F-40: state written on a strain inside a Ray task would stay in the worker.
        n_infected, travel_distance = compute_n_infected_travel_distance(domain, strain_properties, carrier,
                                                                         superspreaders)
        return cls.infect_individuals_from(state, fitness_function, strain_properties, carrier, travel_distance,
                                           n_infected, time)

    @classmethod
    def infect_individuals_from(cls, state: PandemicState, fitness_function: Callable[[Solution], float],
                                strain_properties: StrainProperties, carrier: Solution, travel_distance: int,
                                n_infected: int, time: int) -> SolutionSet:
        """
        Infect ``n_infected`` individuals from a carrier. Before social distancing they
        are placed at the travel distance; from then on at distance one, and each is
        isolated with probability p_isolation. Only those that enter the population are
        evaluated.
        """
        # F-57: an individual is evaluated once it enters the population, as in the original
        # Java, where the isolated and the rejected were never evaluated. Evaluating every
        # one spent about two thirds of the evaluations on individuals whose value never
        # competed for the best. Neither isolation nor admission reads the fitness, and
        # evaluating draws nothing, so the pandemic takes the same path.
        infected_population: SolutionSet = SolutionSet()

        for _ in range(0, n_infected):

            # If the current disease time is not affected by the social_distancing policy, the current
            # individual infects another with a travel distance (using infect), and it is added
            # to the newly infected population.
            if time < strain_properties.social_distancing:
                new_infected_individual = infect(carrier, fitness_function, travel_distance,
                                                 strain_properties.infection_alteration_limit, evaluate=False)
                if cls.admit(state, strain_properties, infected_population, new_infected_individual):
                    new_infected_individual.evaluate(fitness_function)

            # After social_distancing iterations (when the social_distancing policy is applied),
            # the current individual infects another with a travel distance of one (using infect) then,
            # the newly infected individual is isolated with probability p_isolation. The
            # comparison used to run the other way, infecting when the draw fell below
            # p_isolation, so the parameter meant the probability of NOT isolating: the
            # published pseudocode reads that way, but the paper's text and its Figure 5 do
            # not, and more isolation made the pandemic grow (F-27).
            else:
                new_infected_individual = infect(carrier, fitness_function, 1,
                                                 strain_properties.infection_alteration_limit, evaluate=False)
                if get_rng().random() < strain_properties.p_isolation:
                    cls.isolate(state, new_infected_individual)
                elif cls.admit(state, strain_properties, infected_population, new_infected_individual):
                    new_infected_individual.evaluate(fitness_function)
        return infected_population

    @classmethod
    def isolate(cls, state: PandemicState, individual: Solution) -> None:
        """
        What happens to an individual that isolates: it is counted, and the point
        stays open to be infected again. A subclass may override it.
        """
        # F-45: sending the isolated to the recovered, as the paper does, was measured
        # to search worse on binary domains; see LocalPandemicState.isolate.
        state.isolate(individual)

    @classmethod
    def admit(cls, state: PandemicState, strain_properties: StrainProperties,
              new_infected_population: SolutionSet, new_infected_individual: Solution) -> bool:
        """
        Let a newly infected individual into the next population unless the pandemic
        already knows it: a dead one never enters, a recovered one only with
        p_re_infection, leaving the recovered when it does.

        :return: Whether it entered, not being in the population already.
        :rtype: bool
        """
        size = len(new_infected_population)
        # Get the global individual state.
        individual_state: IndividualState = state.get_individual_state(new_infected_individual)

        # If the new individual is not in global death and recovered sets, then insert it in the next population.
        if not individual_state.dead and not individual_state.recovered:
            new_infected_population.add(new_infected_individual)

        # If the new individual is in the global recovered set, then check if it can be reinfected with
        # p_reinfection. If it can be reinfected, insert it into the new population and remove it from the global
        # recovered set.
        elif individual_state.recovered:
            if get_rng().random() < strain_properties.p_re_infection:
                new_infected_population.add(new_infected_individual)
                state.get_infected_again(new_infected_individual)
        return len(new_infected_population) > size

    def infect_individuals(self, carrier_individual: Solution, travel_distance: int, n_infected: int) -> SolutionSet:
        """The contagion of one carrier with the strain's own state, properties and time. Deprecated: it will be removed in version 2.0."""
        warnings.warn("CVOA.infect_individuals is deprecated and will be removed in version 2.0; use CVOA.infect_individuals_from.", DeprecationWarning, stacklevel=2)
        return type(self).infect_individuals_from(self.global_state, self.fitness_function, self.strain_properties,
                                                  carrier_individual, travel_distance, n_infected, self.time)

    def update_new_infected_population(self, new_infected_population: SolutionSet,
                                       new_infected_individual: Solution) -> None:
        """ It updates the next infected population with a new infected individual.

        :param new_infected_population: The population of the next iteration.
        :param new_infected_individual: The new infected individual that will be inserted into the netx iteration set.
        :type new_infected_population: set of :py:class:`~metagen.framework.Solution`
        :type new_infected_individual: :py:class:`~metagen.framework.Solution`

        Deprecated: it will be removed in version 2.0.
        """
        warnings.warn("CVOA.update_new_infected_population is deprecated and will be removed in version 2.0; use CVOA.admit.", DeprecationWarning, stacklevel=2)
        type(self).admit(self.global_state, self.strain_properties, new_infected_population, new_infected_individual)

    def update_pandemic_global_state(self) -> None:
        """
        Settle the fate of this iteration's carriers before they spread: the worst die,
        the best become the superspreaders, the rest recover; and keep the strain's and
        the pandemic's best up to date.

        A share ``p_die`` of the carriers, the worst ones, dies, and a share
        ``p_superspreader`` of the survivors, the best ones, superspreads. Both are
        picked with a heap, in ``n log k``, and the superspreaders are chosen anew in
        every iteration. A lone carrier never dies. A subclass may override this method.
        """
        # F-48: this is what the original Java did before its ``sets`` branch, which
        # replaced sorting the population with bounded sets filled in order of arrival
        # to save time; that replacement also inverted the selection, so the best died
        # and the worst superspread, and MetaGen inherited it. The heap is the saving
        # that branch was after, done right. A lone carrier never dies, as in the Java.
        carriers = list(self.infected)
        number_of_deaths = math.ceil(self.strain_properties.p_die * len(carriers)) if len(carriers) > 1 else 0
        number_of_superspreaders = math.ceil(self.strain_properties.p_superspreader * len(carriers))

        dying = SolutionSet(heapq.nlargest(number_of_deaths, carriers, key=Solution.get_fitness))
        survivors = [carrier for carrier in carriers if carrier not in dying]
        self.superspreaders = SolutionSet(heapq.nsmallest(number_of_superspreaders, survivors,
                                                          key=Solution.get_fitness))
        self.dead.update(dying)

        for individual in carriers:
            if individual not in dying:
                self.global_state.recover_if_not_dead(individual)

            self.record_if_best(individual)

        self.global_state.update_deaths(self.dead)
        self.global_state.update_recovered_with_deaths()

    def record_if_best(self, individual: Solution) -> None:
        """Keep an evaluated individual as the strain's and the pandemic's best if it is."""
        if individual.get_fitness() < self.global_state.get_best_individual().get_fitness():
            self.global_state.update_best_individual(individual)
            self.best_strain_solution_found = True
            self._log(f"New global best individual found at {self.time}! ({individual})")

        if individual.get_fitness() < self._best_of_strain().get_fitness():
            self.best_strain_solution = individual

    def stopping_criterion(self) -> bool:
        """
        Whether the strain stops: when nobody is infected any more, when the pandemic
        has lasted ``pandemic_duration`` steps or, if that is None, when it has gone a
        thousand steps in a row without a new infection, when the best of the strain has not
        improved for ``max_iterations_without_improvement`` steps (if the strain sets
        it), or when the budget of the pandemic is spent.

        :return: True if the strain stops, False otherwise.
        :rtype: bool
        """

        # When the strain is stopped?

        # First condition: When there are no infected individuals
        first_condition: bool = self.epidemic == False

        # Second condition: When the pandemic duration has been reached
        # >=, not >: time counts the iterations done, so > ran one more than
        # pandemic_duration, against its docstring and the authors' Java, whose loop is
        # "while (epidemic && time < max_time)" from 0 (F-69).
        # None sets no limit, and the launchers then ask for a budget. The best of the strain
        # joins every population, so the first condition never holds, and on a small discrete
        # domain with everybody dead or recovered the strain would go on without evaluating,
        # out of reach of max_evaluations.
        duration = self.strain_properties.pandemic_duration
        second_condition: bool = (self.iterations_without_infections >= QUIET_ITERATIONS if duration is None
                                  else self.time >= duration)

        # Third condition: when the strain has spent too long without improving.
        # This used to be "best_strain_solution_found and self.time > 1", with a
        # flag nothing ever cleared, so a strain died right after its first
        # improvement (F-23). Off unless the strain asks for it.
        stagnation_limit = self.strain_properties.max_iterations_without_improvement
        third_condition = (stagnation_limit is not None
                           and self.iterations_without_improvement >= stagnation_limit)

        # Fourth condition: when the pandemic has spent the budget its launcher gave it,
        # shared by every strain (F-76).
        return first_condition or second_condition or third_condition or self.global_state.budget_spent()

    def post_execution(self) -> None:
        """Send what the strain wrote last to the shared state, and log how the pandemic ended."""
        # On Ray, what the strain wrote last on the shared state reaches it now (E-09).
        self.global_state.flush()
        self._log(f"Pandemic finished at {self.time} with best individual: {self.best_strain_solution}")
        super().post_execution()

    def r0_report(self, new_infections: int) -> str:
        """
        A line on the spread of the strain: the newly infected, the recovered of the
        pandemic and their ratio, R0, which is the newly infected alone while nobody has
        recovered.

        :param new_infections: How many individuals were newly infected in the step.
        :type new_infections: int
        :return: The line.
        :rtype: str
        """
        recovered = self.global_state.get_recovered_len()
        r0: float = new_infections
        if recovered != 0:
            r0 = new_infections / recovered
        report = "New infected = " + str(new_infections) + ", Recovered = " + str(recovered) + ", R0 = " + str(r0)
        return report

    def __str__(self):
        """ String representation of a :py:class:`~metagen.metaheuristics.CVOA` object (a strain).
        """
        res = ""
        res += self.strain_properties.strain_id + "\n"
        res += "Max time = " + str(self.strain_properties.pandemic_duration) + "\n"
        res += "Infected strain = " + str(self.infected) + "\n"
        res += "Super spreader strain = " + \
               str(self.superspreaders) + "\n"
        res += "Death strain = " + str(self.dead) + "\n"
        res += "MAX_SPREAD = " + str(self.strain_properties.spreading_rate) + "\n"
        res += "MIN_SUPERSPREAD = " + \
               str(self.strain_properties.min_superspreading_rate) + "\n"
        res += "MAX_SUPERSPREAD = " + \
               str(self.strain_properties.max_superspreading_rate) + "\n"
        res += "SOCIAL_DISTANCING = " + str(self.strain_properties.social_distancing) + "\n"
        res += "P_ISOLATION = " + str(self.strain_properties.p_isolation) + "\n"
        res += "P_TRAVEL = " + str(self.strain_properties.p_travel) + "\n"
        res += "P_REINFECTION = " + str(self.strain_properties.p_re_infection) + "\n"
        res += "SUPERSPREADER_PERC = " + str(self.strain_properties.p_superspreader) + "\n"
        res += "DEATH_PERC = " + str(self.strain_properties.p_die) + "\n"
        return res
