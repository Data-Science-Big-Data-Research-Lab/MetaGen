Domain
=================

.. contents:: Table of Contents
    :depth: 3

=================
Definitions
=================
   
The ``Domain`` class describes the space of the solutions: which variables a solution has, of which type, and between which bounds. A variable is of one of these kinds:

* **Basic**: a single value.

    * ``INTEGER``: an integer between a minimum and a maximum, optionally on a grid of a given step that starts at the minimum. Its bounds and its step are integers.
    * ``REAL``: a finite floating point number between a minimum and a maximum, optionally on a grid of a given step that starts at the minimum. Its bounds and its step are finite numbers.

    With a step, only the values on the grid are valid: with a step of 3 from 1, an integer takes 1, 4, 7 and so on, and setting it to 5 raises a ``ValueError``. A real is on the grid within its rounding, so ``0.1 * 3`` is on the grid of 0.1.
    * ``CATEGORICAL``: one value out of a list of categories, which must all be of the same type (``int``, ``float``, ``str`` or ``bool``) and must not repeat. A single category is allowed, to fix a hyperparameter to one value.

* **Structure**: a list whose elements share one definition, which may be basic, a group or another structure, or have one definition per position (see below). A **static** structure has a fixed length; a **dynamic** one has a length between a minimum and a maximum, optionally on a grid of a given step, and the search changes it.
* **Permutation**: an ordering of a fixed set of distinct elements, each of them exactly once, such as the order in which to visit some cities. It reads as a list, and every metaheuristic keeps it a valid ordering: mutations swap positions and the genetic algorithms cross orderings over with the order crossover.
* **Subset**: a selection of some of a fixed set of distinct elements, between a minimum and a maximum number of them, such as the features a model uses or the items that go into a knapsack. It reads as a list in the order the elements were given, and can be set from a list, a tuple or a set in any order. Mutations add, remove or change one element at a time, and the genetic algorithms cross two selections at one point.
* **Group**: a set of named variables that travel together, such as the settings of one layer of a neural network. A structure of groups describes, for instance, an architecture with a variable number of layers.

.. code-block:: python

    from metagen.framework import Domain

    domain = Domain()
    domain.define_real("learning_rate", 0.0001, 0.1)
    domain.define_integer("batch_size", 16, 256, 16)            # 16, 32, 48 ... 256
    domain.define_categorical("solver", ["adam", "sgd"])

    domain.define_group("layer")
    domain.define_integer_in_group("layer", "neurons", 8, 128)
    domain.define_real_in_group("layer", "dropout", 0.0, 0.5)
    domain.define_dynamic_structure("architecture", 1, 4)       # one to four layers
    domain.set_structure_to_variable("architecture", "layer")

By default the elements of a structure share one definition. With ``set_structure_to_variables`` every **position** gets a definition of its own instead, one already defined variable per position, in order: as many as the length of a static structure or the maximum length of a dynamic one. Element ``i`` is then always drawn, mutated and checked against the ``i``-th definition, and a dynamic structure grows and shrinks at its end, so that the elements keep their positions. The definitions may differ in range and in type, and may be groups.

.. code-block:: python

    from metagen.framework import Domain

    domain = Domain()
    domain.define_dynamic_structure("filters", 1, 3)       # one to three convolutional layers
    domain.define_integer("first", 8, 32)
    domain.define_integer("second", 16, 64)
    domain.define_integer("third", 32, 128)
    domain.set_structure_to_variables("filters", ["first", "second", "third"])

A solution of this domain holds ``[20]``, ``[12, 40]`` or ``[30, 50, 100]``, for instance: the first element is always between 8 and 32, the second between 16 and 64 and the third between 32 and 128. As with ``set_structure_to_variable``, the variables move into the structure unless ``remember=True`` is given.

A **grid** covers values such as the multiples of a number, and a **permutation** an ordering without repetitions:

.. code-block:: python

    from metagen.framework import Domain

    domain = Domain()
    domain.define_integer("even", 2, 20, 2)                  # 2, 4, 6 ... 20
    domain.define_permutation("route", [1, 2, 3, 4, 5, 6, 7, 8])

A real or an integer that spans several orders of magnitude, such as a learning rate or a number of trees, is declared on a **logarithmic scale** with ``log=True``: it needs a positive minimum and takes no step. The solution holds the value itself, while the metaheuristics draw, mutate, cross and model it on its logarithm, so that every order of magnitude of the range is searched alike; on a linear scale almost every value drawn from ``[1e-5, 1e-1]`` would fall in its last order of magnitude. A ``RelativeAlteration`` of such a variable is a share of its orders of magnitude, and a number, a distance on the natural logarithm. The same argument is accepted by the definitions in groups and by ``set_structure_to_real`` and ``set_structure_to_integer``:

.. code-block:: python

    from metagen.framework import Domain, Solution
    from metagen.framework import set_seed

    domain = Domain()
    domain.define_real("learning_rate", 1e-5, 1e-1, log=True)
    domain.define_integer("n_estimators", 10, 5000, log=True)
    set_seed(0)
    solution = Solution(domain)
    print(round(solution["learning_rate"], 6), solution["n_estimators"])   # 0.023861 1097

A **subset** is declared with its elements and, optionally, the fewest and the most of them a selection may hold, one and all of them by default. This one chooses between one and three features:

.. code-block:: python

    from metagen.framework import Domain, Solution

    domain = Domain()
    domain.define_subset("features", ["age", "income", "debt", "score", "region"], 1, 3)

    solution = Solution(domain)
    solution.set("features", {"score", "age"})
    print(solution["features"])                             # ['age', 'score']

A knapsack is a subset of the items whose weight must not exceed a capacity. The capacity goes into the fitness function as a penalty, and the genetic algorithm searches the selections:

.. code-block:: python

    from metagen.framework import Domain, Solution
    from metagen.metaheuristics import GA
    from metagen.metaheuristics import GAConnector

    weights = [12, 7, 11, 8, 9, 6, 14, 5, 10, 13, 4, 15, 3, 9, 7, 11, 6, 8, 12, 5]
    values = [24, 13, 23, 15, 16, 11, 28, 9, 20, 25, 7, 30, 5, 17, 14, 21, 12, 15, 22, 10]
    capacity = 60

    domain = Domain(GAConnector())
    domain.define_subset("items", list(range(len(weights))), 0)

    def fitness(solution: Solution) -> float:
        items = solution["items"]
        weight = sum(weights[i] for i in items)
        return -sum(values[i] for i in items) + 10 * max(0, weight - capacity)

    best_solution = GA(domain, fitness, seed=0).run()
    print(best_solution["items"], -best_solution.get_fitness())

Other constraints between variables, such as one having to be smaller than another, are expressed in the fitness function: return a penalty, a value worse than any feasible solution can reach, for the solutions that break them.

.. code-block:: python

    from metagen.framework import Domain, Solution

    domain = Domain()
    domain.define_integer("min_samples_split", 2, 20)
    domain.define_integer("min_samples_leaf", 1, 20)

    def fitness(solution: Solution) -> float:
        if solution["min_samples_leaf"] >= solution["min_samples_split"]:
            return 1e6                                        # infeasible
        return solution["min_samples_split"] + solution["min_samples_leaf"]

A variable can be **conditional**: active only when another one takes some values, like a momentum that only means something for one of the solvers. ``set_condition`` declares it, over a variable at the top level of the domain that depends on an integer or a categorical one, also at the top level and not conditional itself:

.. code-block:: python

    from metagen.framework import Domain

    domain = Domain()
    domain.define_categorical("solver", ["adam", "sgd"])
    domain.define_real("momentum", 0.5, 0.99)
    domain.set_condition("momentum", "solver", ["sgd"])     # active only with sgd

While it is inactive, ``solution["momentum"]`` returns ``None`` and ``solution.is_active("momentum")`` returns ``False``. The metaheuristics do not spend mutations on it, two solutions that differ only in it are the same solution, and the models of ``TPE`` and ``KernelTPE`` learn it only from the solutions in which it was active. Its value is kept, so it comes back with a valid one when the variable becomes active again.

Internally every definition answers ``get_attributes()`` with a tuple whose first element names its type:

* ``("INTEGER", minimum, maximum, step)`` and ``("REAL", minimum, maximum, step)``, with ``None`` as the step when there is no grid.
* ``("CATEGORICAL", [categories])``.
* ``("DEFINITION", {"name": attributes, ...})`` for a group.
* ``("STATIC", length, attributes of the element)`` for a static structure.
* ``("DYNAMIC", minimum length, maximum length, length step, attributes of the element)`` for a dynamic one.
* ``("PERMUTATION", [elements])`` for a permutation.
* ``("SUBSET", [elements], minimum size, maximum size)`` for a subset.
* In a structure with a definition per position, the attributes of the element are a tuple with the attributes of each position.

An integer or a real definition also gives its bounds by name: ``min_value``, ``max_value`` and ``step``, besides ``log``.

The details of the definition are described in the `Core`_.

=================
Domain class
=================

.. currentmodule:: metagen.framework

.. autosummary::
    ~Domain.__init__
    ~Domain.define_integer
    ~Domain.define_real
    ~Domain.define_categorical
    ~Domain.define_permutation
    ~Domain.define_subset
    ~Domain.define_group
    ~Domain.define_integer_in_group
    ~Domain.define_real_in_group
    ~Domain.define_categorical_in_group
    ~Domain.link_variable_to_group
    ~Domain.define_dynamic_structure
    ~Domain.define_static_structure
    ~Domain.set_structure_to_integer
    ~Domain.set_structure_to_real
    ~Domain.set_structure_to_variable
    ~Domain.set_structure_to_variables
    ~Domain.set_condition
    ~Domain.get_core

.. autoclass:: metagen.framework.Domain
    :members:
    :show-inheritance:

=================
Core
=================

.. inheritance-diagram:: metagen.framework.domain.core
    :top-classes: metagen.framework.domain.core.Base, metagen.framework.domain.core.BaseStructureDefinition
    :parts: 1
    :private-bases:

Base
----------
.. autoclass:: metagen.framework.domain.Base
    :members:
    :show-inheritance:

.. autoclass:: metagen.framework.domain.BaseDefinition
    :members:
    :show-inheritance:

.. autoclass:: metagen.framework.domain.BaseStructureDefinition
    :members:
    :show-inheritance:


IntegerDefinition
----------------------------
.. autoclass:: metagen.framework.domain.IntegerDefinition
    :members:
    :inherited-members:

RealDefinition
----------------------------
.. autoclass:: metagen.framework.domain.RealDefinition
    :members:
    :inherited-members:

CategoricalDefinition
----------------------------
.. autoclass:: metagen.framework.domain.CategoricalDefinition
    :members:
    :show-inheritance:

PermutationDefinition
----------------------------
.. autoclass:: metagen.framework.domain.PermutationDefinition
    :members:
    :show-inheritance:

SubsetDefinition
----------------------------
.. autoclass:: metagen.framework.domain.SubsetDefinition
    :members:
    :show-inheritance:

DynamicStructureDefinition
----------------------------
.. autoclass:: metagen.framework.domain.DynamicStructureDefinition
    :members:
    :show-inheritance:

StaticStructureDefinition
----------------------------
.. autoclass:: metagen.framework.domain.StaticStructureDefinition
    :members:
    :show-inheritance:

Definition
----------------------------
.. autoclass:: metagen.framework.domain.Definition
    :members:
    :show-inheritance:

