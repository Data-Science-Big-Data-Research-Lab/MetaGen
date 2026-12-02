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
from concurrent.futures.thread import ThreadPoolExecutor
from datetime import timedelta
from time import time
from typing import Callable, List, Optional

from metagen.framework import Domain, Solution
from metagen.framework.rng import own_generators, set_seed, spawn_seed
from metagen.logging.metagen_logger import metagen_logger

from metagen.metaheuristics._parameters import require_integer, require_number
from metagen.metaheuristics.cvoa.common_tools import (BudgetedFitness, StrainProperties, pandemic_report,
                                                     require_an_end)
from metagen.metaheuristics.cvoa.cvoa import CVOA
from metagen.metaheuristics.cvoa.local_state import LocalPandemicState
from metagen.metaheuristics.tools import solution_class


def run_strain(global_state: LocalPandemicState, domain: Domain, fitness_function: Callable[[Solution], float],
               strain_properties: StrainProperties, update_isolated: bool = False, log_dir: Optional[str] = None,
               strain_class: type[CVOA] = CVOA, seed: Optional[int] = None) -> Solution:
    """
    Build one strain on the shared state, run it and return the best solution it found. With a
    seed, the strain draws from generators of its own for the thread, seeded with it; without
    one, from the generators already in use.

    :param global_state: The state every strain of the pandemic shares.
    :type global_state: LocalPandemicState
    :param domain: The problem domain.
    :type domain: Domain
    :param fitness_function: Function to evaluate solutions.
    :type fitness_function: Callable[[Solution], float]
    :param strain_properties: The parameters of the strain.
    :type strain_properties: StrainProperties
    :param update_isolated: Passed on to the strain.
    :type update_isolated: bool, optional
    :param log_dir: Directory the TensorBoard logs are written to. None, the default, writes nothing.
    :type log_dir: str or None, optional
    :param strain_class: The class the strain is built from (default is CVOA).
    :type strain_class: type[CVOA], optional
    :param seed: The seed of the strain's own generators, or None.
    :type seed: int or None, optional
    :return: The best solution the strain found.
    :rtype: Solution
    """
    if seed is None:
        return strain_class(global_state, domain, fitness_function, strain_properties, update_isolated, log_dir).run()
    with own_generators(seed):
        return strain_class(global_state, domain, fitness_function, strain_properties, update_isolated, log_dir).run()



def cvoa_launcher(strains: List[StrainProperties], domain: Domain, fitness_function: Callable[[Solution], float],
                  update_isolated: bool = False, log_dir: Optional[str] = None,
                  seed: Optional[int] = None, strain_class: type[CVOA] = CVOA,
                  max_evaluations: Optional[int] = None, timeout: Optional[float] = None) -> Solution:
    """
    Run a CVOA pandemic over the given strains, one thread per strain, and return the best solution.

    :param strains: The strains taking part in the pandemic.
    :type strains: List[StrainProperties]
    :param domain: The problem domain.
    :type domain: Domain
    :param fitness_function: Function to evaluate solutions.
    :type fitness_function: Callable[[Solution], float]
    :param update_isolated: Kept for compatibility and ignored: every isolated
        individual is recorded.
    :type update_isolated: bool, optional
    :param log_dir: Directory the TensorBoard logs are written to. None, the default, writes nothing.
    :type log_dir: str or None, optional
    :param seed: Seed making the pandemic reproducible (default is None). With several
        strains each draws from its own generators, seeded from this one; the order in
        which they reach the shared state still depends on timing.
    :type seed: Optional[int], optional
    :param strain_class: The class every strain is built from (default is CVOA). A subclass of CVOA changes what a strain does; the launcher does not.
    :type strain_class: type[CVOA], optional
    :param max_evaluations: The most evaluations of the fitness function the whole pandemic
        may make, shared by every strain; None, the default, sets no limit. See
        :py:class:`~metagen.metaheuristics.StrainProperties` for what a pandemic costs.
    :type max_evaluations: int or None, optional
    :param timeout: The most seconds the pandemic may evaluate for; None, the default, sets
        no limit.
    :type timeout: float or None, optional
    :return: The best solution found across every strain.
    :rtype: Solution
    :raises ValueError: If ``max_evaluations`` is not a positive integer or ``timeout`` a
        positive number, or if neither is given and a strain has no ``pandemic_duration``.

    Once the budget is spent, nothing more is evaluated: the iteration in course ends
    without calling the fitness function, and every strain stops after it.
    """
    require_integer("max_evaluations", max_evaluations, 1, optional=True)
    require_number("timeout", timeout, above=0, optional=True)
    require_an_end(strains, max_evaluations, timeout)
    if seed is not None:
        set_seed(seed)

    # Initialize the global state
    solution_type = solution_class(domain)
    global_state = LocalPandemicState(solution_type(domain, connector=domain.get_connector()), max_evaluations,
                                      timeout)
    if global_state.budget.limited():
        fitness_function = BudgetedFitness(fitness_function, global_state)

    # One strain has nobody to share the generators with and stays on the process's, so
    # what a seed gives a single strain does not change. Several sharing them made the
    # fitness of a seed differ between repeated runs in 29 of 32 cases of three strains.
    several = len(strains) > 1

    t1 = time()
    with ThreadPoolExecutor(max_workers=len(strains)) as executor:
        futures = {strain.strain_id: executor.submit(run_strain, global_state, domain, fitness_function, strain, update_isolated, log_dir,
                                                      strain_class, spawn_seed() if several else None)
                   for strain in strains}
    t2 = time()

    best_solution = global_state.get_best_individual()

    output = pandemic_report(((strain_id, future.result()) for strain_id, future in futures.items()),
                             best_solution, global_state.get_pandemic_report(), timedelta(seconds=t2 - t1))
    metagen_logger.info(output)


    return best_solution