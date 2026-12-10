"""The strains set up to tune hyperparameters, and the pandemics with no limit of iterations
they run: what stops them, and what the launchers ask for."""
import threading

import pytest

from metagen.framework import Domain, Solution
from metagen.metaheuristics import CVOA, ProbabilisticCVOA, StrainProperties, cvoa_launcher, tuning_strains
from metagen.metaheuristics.cvoa.local_state import LocalPandemicState


def _domain():
    domain = Domain()
    domain.define_real("x", -5.0, 5.0)
    domain.define_integer("n", 0, 100)
    domain.define_categorical("c", ["a", "b", "c"])
    return domain


def _fitness(solution):
    return (solution["x"] - 1.234) ** 2 + abs(solution["n"] - 42) + (solution["c"] != "b")


class _Recorder:
    """A fitness function that keeps every value it gives, from any thread."""

    def __init__(self):
        self.values = []
        self.lock = threading.Lock()

    def __call__(self, solution):
        value = _fitness(solution)
        with self.lock:
            self.values.append(value)
        return value


def test_the_default_properties_of_a_strain_are_the_ones_the_paper_suggests():
    # tuning_strains is a setup next to them and does not change them.
    assert StrainProperties() == StrainProperties(
        strain_id="Strain#1", pandemic_duration=30, spreading_rate=5, min_superspreading_rate=6,
        max_superspreading_rate=15, social_distancing=7, p_isolation=0.7, p_travel=0.1, p_re_infection=0.02,
        p_superspreader=0.1, p_die=0.05, max_iterations_without_improvement=None, infection_alteration_limit=None)


def test_the_tuning_strains_are_alike_but_for_their_name():
    assert len(tuning_strains()) == 2
    strains = tuning_strains(3)
    assert [strain.strain_id for strain in strains] == ["Strain#1", "Strain#2", "Strain#3"]
    assert len({strain._replace(strain_id="") for strain in strains}) == 1
    assert all(strain.pandemic_duration is None for strain in strains)


@pytest.mark.parametrize("n", [0, -1, 2.5, "2", None, True])
def test_a_wrong_number_of_strains_is_rejected(n):
    with pytest.raises(ValueError, match="n "):
        tuning_strains(n)


def test_a_strain_with_no_duration_is_not_stopped_by_the_iterations():
    domain = _domain()
    state = LocalPandemicState(Solution(domain))
    for duration, stops in ((None, False), (30, True)):
        strain = CVOA(state, domain, _fitness, StrainProperties(pandemic_duration=duration))
        strain.time = 10 ** 6
        assert strain.stopping_criterion() is stops


@pytest.mark.parametrize("strains", [1, 2, 3])
def test_the_tuning_strains_spend_the_whole_budget(strains):
    # The same strains limited to a few iterations end long before it.
    recorder = _Recorder()
    best = cvoa_launcher(tuning_strains(strains), _domain(), recorder, seed=1, max_evaluations=600)
    assert len(recorder.values) == 600
    assert best.get_fitness() == min(recorder.values) == _fitness(best)

    short = _Recorder()
    cvoa_launcher([strain._replace(pandemic_duration=5) for strain in tuning_strains(strains)], _domain(), short,
                  seed=1, max_evaluations=600)
    assert len(short.values) < 600


def test_a_seed_reproduces_a_pandemic_with_no_limit_of_iterations():
    runs = [cvoa_launcher(tuning_strains(1), _domain(), _fitness, seed=7, max_evaluations=200) for _ in range(2)]
    assert runs[0] == runs[1] and runs[0].get_fitness() == runs[1].get_fitness()


def test_a_timeout_stops_a_pandemic_with_no_limit_of_iterations():
    import time
    start = time.perf_counter()
    cvoa_launcher(tuning_strains(), _domain(), _fitness, seed=1, timeout=0.3)
    assert time.perf_counter() - start < 10


@pytest.mark.parametrize("strain_class", [CVOA, ProbabilisticCVOA])
@pytest.mark.parametrize("strains", [1, 2])
def test_a_pandemic_with_nobody_left_to_infect_ends_before_its_budget(strain_class, strains):
    # The best of the strain joins every population, so it is never empty: with every point of
    # this domain recovered or dead the strain went on for good without evaluating anything.
    domain = Domain()
    domain.define_integer("n", 0, 9)
    values = []

    def fitness(solution):
        values.append(solution["n"])
        return abs(solution["n"] - 4)

    endless = [strain._replace(p_re_infection=0.0) for strain in tuning_strains(strains)]
    best = cvoa_launcher(endless, domain, fitness, seed=0, strain_class=strain_class, max_evaluations=10 ** 6)
    assert len(values) < 1000
    assert best.get_fitness() == min(abs(n - 4) for n in values)


@pytest.mark.parametrize("strain_class", [CVOA, ProbabilisticCVOA])
def test_without_a_budget_a_strain_with_no_duration_is_rejected(strain_class):
    strains = [StrainProperties("bounded"), StrainProperties("endless", pandemic_duration=None)]
    with pytest.raises(ValueError, match="endless.*max_evaluations or timeout"):
        cvoa_launcher(strains, _domain(), _fitness, strain_class=strain_class)


def test_the_distributed_launcher_asks_for_a_budget_too():
    pytest.importorskip("ray")
    from metagen.metaheuristics import distributed_cvoa_launcher
    with pytest.raises(ValueError, match="max_evaluations or timeout"):
        distributed_cvoa_launcher(tuning_strains(), _domain(), _fitness)


def test_the_tuning_strains_spend_the_whole_budget_on_ray(ray_runtime):
    import ray
    from metagen.metaheuristics import distributed_cvoa_launcher

    @ray.remote
    class Counter:
        def __init__(self):
            self.n = 0

        def add(self):
            self.n += 1

        def total(self):
            return self.n

    counter = Counter.remote()

    def fitness(solution):
        ray.get(counter.add.remote())
        return (solution["x"] - 1.234) ** 2 + abs(solution["n"] - 42)

    best = distributed_cvoa_launcher(tuning_strains(), _domain(), fitness, seed=1, max_evaluations=150)
    assert ray.get(counter.total.remote()) == 150
    assert best.get_fitness() < float("inf")
