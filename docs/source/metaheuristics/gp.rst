.. include:: ../aliases.rst

Bayesian optimization with a Gaussian process
=============================================

|gp| is Bayesian optimization with a Gaussian process (Rasmussen and Williams, 2006): it fits a
process to every solution evaluated so far and evaluates, in each iteration, the solution that
maximizes the expected improvement over the best one (Jones et al., 1998), here in the numerically
stable form of its logarithm (Ament et al., 2023), with a Matérn 5/2 kernel as is usual when tuning
hyperparameters (Snoek et al., 2012). Every evaluation informs the next, which makes it a good
choice when each evaluation is expensive, such as training a model, and the budget is a few dozen
or a few hundred evaluations. The priors of the process and the search of the acquisition follow
the Gaussian process sampler of Optuna (Akiba et al., 2019), written on NumPy and SciPy; that part
of the code keeps the license of Optuna, which goes with it in the package ``metagen.metaheuristics.gp``.

The whole domain becomes a unit cube: integers and numbers with a step are searched on their grid,
and on a logarithmic scale when their definition says so; a categorical variable is one dimension
whose values are only equal or different; a subset is one dimension per element, and only sizes
its definition allows are proposed (a subset of a fixed size is searched by swapping one of its
elements for one left out); a dynamic structure adds its length and the positions it may
hold; a conditional variable whose condition does not hold takes a fixed value, so that two
solutions that both leave it out do not differ on it. A permutation is not part of the model: the
next solution takes the one of the best solution, moved by one swap.

Fitting the process costs more as the solutions grow, with the cube of their number, so for runs of
thousands of evaluations |kernel_tpe| or a population-based metaheuristic suit better. The process
runs many operations on small matrices, and they run on one thread of the linear algebra library
(through ``threadpoolctl``, which the package installs), which is faster for matrices of that
size. The limit holds for the whole process while a solution is being proposed, and not
while the fitness function runs.

.. code-block:: python

    from metagen.framework import Domain
    from metagen.metaheuristics import GaussianProcessSearch

    domain = Domain()
    domain.define_categorical("solver", ["sgd", "adam"])
    domain.define_real("momentum", 0.0, 0.99)
    domain.set_condition("momentum", "solver", ["sgd"])
    domain.define_real("learning_rate", 1e-5, 1e-1, log=True)
    domain.define_integer("units", 4, 512, log=True)

    def fitness_function(solution):
        error = abs(solution["units"] - 64) / 64 + abs(solution["learning_rate"] - 1e-3) * 100
        return error + (0.0 if solution["solver"] == "adam" else 1.0 - solution["momentum"])

    search = GaussianProcessSearch(domain, fitness_function, max_evaluations=40, seed=0)
    best_solution = search.run()
    print(search.evaluations, search.stop_reason)   # 40 max_evaluations

.. autoclass:: metagen.metaheuristics.GaussianProcessSearch
    :members:
    :show-inheritance:

References
----------

- Akiba, T., Sano, S., Yanase, T., Ohta, T. and Koyama, M. (2019). Optuna: a next-generation
  hyperparameter optimization framework. *Proceedings of the 25th ACM SIGKDD International
  Conference on Knowledge Discovery & Data Mining*, 2623-2631.
- Ament, S., Daulton, S., Eriksson, D., Balandat, M. and Bakshy, E. (2023). Unexpected improvements
  to expected improvement for Bayesian optimization. *Advances in Neural Information Processing
  Systems 36*.
- Jones, D. R., Schonlau, M. and Welch, W. J. (1998). Efficient global optimization of expensive
  black-box functions. *Journal of Global Optimization*, 13(4), 455-492.
- Rasmussen, C. E. and Williams, C. K. I. (2006). *Gaussian Processes for Machine Learning*. MIT
  Press.
- Snoek, J., Larochelle, H. and Adams, R. P. (2012). Practical Bayesian optimization of machine
  learning algorithms. *Advances in Neural Information Processing Systems 25*.
