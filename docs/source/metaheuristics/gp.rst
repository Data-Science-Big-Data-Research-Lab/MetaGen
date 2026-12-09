.. include:: ../aliases.rst

Bayesian optimization with a Gaussian process
=============================================

|gp| is Bayesian optimization with a Gaussian process (Rasmussen and Williams, 2006): it fits a
process to the solutions evaluated so far and evaluates, in each iteration, the solution that
maximizes the expected improvement over the best one (Jones et al., 1998), here in the numerically
stable form of its logarithm (Ament et al., 2023). Every evaluation informs the next, which makes
it a good choice when each evaluation is expensive, such as training a model (Snoek et al., 2012),
and the budget is a few dozen or a few hundred evaluations. It starts from a scrambled Sobol sequence over the domain.

**The domain** becomes two blocks. Numbers go to a unit cube, one dimension per real, integer or
number with a step; integers and numbers with a step are searched on their grid (Garrido-Merchán and
Hernández-Lobato, 2020), and on a logarithmic scale when their definition says so. Categories go to
a block of their own: one dimension per categorical variable and one per element of a subset, in
or out, and only sizes its definition allows are proposed. A dynamic structure adds its length and
the positions it may hold, and a conditional variable whose condition does not hold takes a fixed
value, so that two solutions that both leave it out do not differ on it (Lévesque et al., 2017). A
permutation is not part of the model: the next solution takes the one of the best solution, moved
by one swap.

**The model** mixes a Matérn 5/2 kernel on the numbers with an exponentiated overlap kernel on the
categories (Wan et al., 2021), as a blend of their sum and their product whose weight is learned
(Ru et al., 2020). Every dimension has its own length scale, with a log-normal prior that grows with
the number of dimensions (Hvarfner et al., 2024), and the length scales, the noise and the blend are
fitted by maximizing their posterior. The values are standardized and made closer to normal by a
Yeo-Johnson transformation (Yeo and Johnson, 2000) before the fit, as HEBO does (Cowen-Rivers et al.,
2022), so that a few very bad solutions do not flatten the rest.

**The search** stays within a trust region (Eriksson et al., 2019): a box around the best solution of
the current local run, longer along the dimensions the model finds less relevant, with a Hamming
radius on the categories (Wan et al., 2021). The region doubles after three improvements in a row
and halves after as many evaluations without one as there are dimensions; when it becomes too
small, the next solution is sought over the whole domain and a new local run starts from it. The
solution proposed comes from local searches started from the best of ``n_preliminary_samples``
points of the region, which alternate a step of gradient ascent on the numbers with a move to a
random neighbor on the categories, where a subset gains, loses or swaps one element (Wan et al.,
2021). The region is worked out again from the solutions evaluated at every iteration.

Under the global distribution model an iteration fits one process to the solutions evaluated and
proposes one solution per slice: each one is sought with those proposed before it taken as
evaluated at the best value so far, the constant liar of Ginsbourger et al. (2010), so that they
differ. The global model is the one that suits |gp|: under the islands model each island proposes
from its share of the solutions, which does not keep the order they were evaluated in, so its trust
region seldom shrinks or restarts.

Fitting the process costs more as the solutions grow, with the cube of their number, so past 300
solutions, while the search stays within a trust region, the process sees only those near it and
the 50 best; for runs of thousands
of evaluations |kernel_tpe| or a population-based metaheuristic suit better. The process runs many
operations on small matrices, and they run on one thread of the linear algebra library (through
``threadpoolctl``, which the package installs), which is faster for matrices of that size. The
limit holds for the whole process while a solution is being proposed, and not while the fitness
function runs.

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
    :exclude-members: layout
    :show-inheritance:

References
----------

- Ament, S., Daulton, S., Eriksson, D., Balandat, M. and Bakshy, E. (2023). Unexpected improvements
  to expected improvement for Bayesian optimization. *Advances in Neural Information Processing
  Systems 36*.
- Cowen-Rivers, A. I. et al. (2022). HEBO: Pushing the limits of sample-efficient hyper-parameter
  optimisation. *Journal of Artificial Intelligence Research*, 74, 1269-1349.
- Eriksson, D., Pearce, M., Gardner, J., Turner, R. D. and Poloczek, M. (2019). Scalable global
  optimization via local Bayesian optimization. *Advances in Neural Information Processing Systems
  32*.
- Garrido-Merchán, E. C. and Hernández-Lobato, D. (2020). Dealing with categorical and
  integer-valued variables in Bayesian optimization with Gaussian processes. *Neurocomputing*, 380,
  20-35.
- Ginsbourger, D., Le Riche, R. and Carraro, L. (2010). Kriging is well-suited to parallelize
  optimization. In *Computational Intelligence in Expensive Optimization Problems*, Springer,
  131-162.
- Hvarfner, C., Hellsten, E. O. and Nardi, L. (2024). Vanilla Bayesian optimization performs great
  in high dimensions. *Proceedings of the 41st International Conference on Machine Learning*, PMLR
  235.
- Jones, D. R., Schonlau, M. and Welch, W. J. (1998). Efficient global optimization of expensive
  black-box functions. *Journal of Global Optimization*, 13(4), 455-492.
- Lévesque, J.-C., Durand, A., Gagné, C. and Sabourin, R. (2017). Bayesian optimization for
  conditional hyperparameter spaces. *International Joint Conference on Neural Networks (IJCNN)*.
- Rasmussen, C. E. and Williams, C. K. I. (2006). *Gaussian Processes for Machine Learning*. MIT
  Press.
- Ru, B., Alvi, A. S., Nguyen, V., Osborne, M. A. and Roberts, S. J. (2020). Bayesian optimisation
  over multiple continuous and categorical inputs. *Proceedings of the 37th International
  Conference on Machine Learning*, PMLR 119.
- Snoek, J., Larochelle, H. and Adams, R. P. (2012). Practical Bayesian optimization of machine
  learning algorithms. *Advances in Neural Information Processing Systems 25*.
- Wan, X., Nguyen, V., Ha, H., Ru, B., Lu, C. and Osborne, M. A. (2021). Think global and act local:
  Bayesian optimisation over high-dimensional categorical and mixed search spaces. *Proceedings of
  the 38th International Conference on Machine Learning*, PMLR 139.
- Yeo, I.-K. and Johnson, R. A. (2000). A new family of power transformations to improve normality
  or symmetry. *Biometrika*, 87(4), 954-959.
