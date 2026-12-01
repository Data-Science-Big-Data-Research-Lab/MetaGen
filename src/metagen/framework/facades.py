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
from copy import deepcopy
from typing import Any, Optional, TypeVar, cast

from metagen.framework import BaseConnector
from metagen.framework.domain import (Base, BaseDefinition,
                                      BaseStructureDefinition,
                                      CategoricalDefinition,
                                      DynamicStructureDefinition,
                                      IntegerDefinition, PermutationDefinition,
                                      RealDefinition, StaticStructureDefinition,
                                      SubsetDefinition)
from metagen.framework.domain.literals import CatVal
from metagen.framework.domain.preconditions import Messages

#: A class of definition, as Domain._definition_class gives it.
_Definition = TypeVar("_Definition", bound=Base)


def _lookup(core: BaseDefinition, name: str) -> Base:
    """The definition of a variable, or an error that names the variable that is missing."""
    if not core.is_variable(name):
        raise ValueError(Messages.definition(name, "d_n"))
    return cast(Base, core.get(name))


def _get_base_type(core: BaseDefinition, var: str | None, remember: bool = False) -> Base | None:
    res: Base | None = None
    if var is not None:
        if not remember:
            res = _lookup(core, var)
            core.delete(var)
        else:
            res = deepcopy(_lookup(core, var))
    return res


def _check_base_type(core: BaseDefinition, var: str, remember: bool = False) -> Base:
    res: Base | None = _get_base_type(core, var, remember)
    if res is None:
        raise ValueError(Messages.definition(var, "d_n"))
    return cast(Base, res)

def _get_group_definition(name: str, variable: Base) -> BaseDefinition:
    if not isinstance(variable, BaseDefinition):
        raise ValueError(Messages.definition(name, "d_g"))
    return cast(BaseDefinition, variable)


def _get_structure_definition(name: str, variable: Base) -> BaseStructureDefinition:
    if not isinstance(variable, BaseStructureDefinition):
        raise ValueError(Messages.definition(name, "d_s"))
    return cast(BaseStructureDefinition, variable)


class Domain:
    """The search space of a problem: the variables to optimize and the values each one may take."""

    def __init__(self, connector: BaseConnector | None = None):
        """
        This class encompasses the domain of the problem by defining a set of variables and its possible values.
        The user must instantiate the class, then, define the variables using the member methods of the class.

        **Example:**

        .. code-block:: python

            >>> new_domain = Domain()
            >>> new_domain.define_integer("IntegerValue", 0, 10)
            >>> new_domain.define_categorical("CategoricalValue", ["C1","C2","C3"])
            >>> new_domain.define_real("RealValue", 0, 1)
            >>> new_domain.define_group("Group")
            >>> new_domain.link_variable_to_group("Group", "RealValue")

        :param connector: The connector that maps the definitions of the domain to the types
            of a solution. None, the default, builds a ``BaseConnector``; the genetic
            algorithms need ``Domain(connector=GAConnector())``.
        :type connector: BaseConnector or None, optional
        """
        # Built here and not in the signature: a default argument is evaluated once,
        # at import time, so every Domain shared one connector and a type registered
        # on any of them rewired all the others (F-12).
        self._connector = BaseConnector() if connector is None else connector
        base_definition = self._definition_class(BaseDefinition, dict)
        self._core: BaseDefinition = base_definition()

    def _definition_class(self, kind: type[_Definition], builtin: Any,
                          structure: Optional[str] = None) -> type[_Definition]:
        """
        The class of definition the connector registers for a builtin type, or for a list
        with the kind of structure, typed as ``kind``.
        """
        # The same cast was written in fifteen methods (OF-13 of the independent audit).
        key = self._connector.get_type(builtin)
        return cast(type[_Definition], self._connector.get_definition(key if structure is None else (key, structure)))

    def define_integer(self, name: str, min_value: int, max_value: int, step: int | None = None,
                       log: bool = False):
        """ It defines an **INTEGER** variable receiving a name as its identifier, the minimum and maximum values that it will
        be able to have, and the step size to traverse the interval.

        :param name: The variable name.
        :param min_value: The minimum value.
        :param max_value: The maximum value.
        :param step: The step size.
        :type name: str
        :type min_value: int
        :type max_value: int
        :type step: int
        :param log: Whether to search the variable on a logarithmic scale, defaults to False:
            drawn, mutated, crossed and modeled on the logarithm of its value, so that each
            order of magnitude weighs the same. It needs a positive minimum and no step.
        :type log: bool
        """
        integer_definition = self._definition_class(IntegerDefinition, int)
        self._core.define(name, integer_definition(min_value, max_value, step, log=log))

    def define_real(self, name: str, min_value: float, max_value: float, step: float | None = None,
                    log: bool = False):
        """ It defines a **REAL** variable receiving a name as its identifier, the minimum and maximum values that it will be
        able to have, and the step size to traverse the interval.

        :param name: The variable name.
        :param min_value: The minimum value.
        :param max_value: The maximum value.
        :param step: The step size.
        :type name: str
        :type min_value: float
        :type max_value: float
        :type step: float
        :param log: Whether to search the variable on a logarithmic scale, defaults to False:
            drawn, mutated, crossed and modeled on the logarithm of its value, so that each
            order of magnitude weighs the same. It needs a positive minimum and no step.
        :type log: bool
        """
        real_definition = self._definition_class(RealDefinition, float)
        self._core.define(name, real_definition(min_value, max_value, step, log=log))

    def define_categorical(self, name: str, categories: CatVal):
        """ It defines a **CATEGORICAL** variable receiving a name as its identifier, and a list with the categories that it
        will be able to have.

        :param name: The variable name.
        :param categories: The list of categories.
        :type name: str
        :type categories: list of int, float or str
        """
        categorical_definition = self._definition_class(CategoricalDefinition, str)
        self._core.define(name, categorical_definition(categories))

    def define_permutation(self, name: str, elements: CatVal):
        """ It defines a **PERMUTATION** variable: an ordering of the given elements, each of them exactly once,
        such as the order in which to visit eight cities. It reads as a list.

        .. code-block:: python

            from metagen.framework import Domain

            domain = Domain()
            domain.define_permutation("route", [1, 2, 3, 4, 5, 6, 7, 8])

        :param name: The variable name.
        :param elements: The elements to order: at least two, distinct and of one type.
        :type name: str
        :type elements: list of int, float or str
        :raises ValueError: if the elements are not valid.
        """
        permutation_definition = self._definition_class(PermutationDefinition, tuple)
        self._core.define(name, permutation_definition(elements))

    def define_subset(self, name: str, elements: CatVal, min_size: int = 1, max_size: Optional[int] = None) -> None:
        """ It defines a **SUBSET** variable: a selection of some of the given elements, between a minimum and
        a maximum number of them, such as the features a model uses or the items that go into a knapsack. It
        reads as a list without repetitions, in the order the elements were given, and it can be set from a
        list, a tuple or a set in any order.

        .. code-block:: python

            from metagen.framework import Domain

            domain = Domain()
            domain.define_subset("features", ["age", "income", "debt", "score", "region"], 1, 3)
            domain.define_subset("items", list(range(30)))    # any number of them, from 1 to 30

        :param name: The variable name.
        :param elements: The elements to choose from: at least one, distinct and of one type.
        :param min_size: The fewest elements a value may hold, zero or more, defaults to 1.
        :param max_size: The most elements a value may hold, defaults to all of them.
        :type name: str
        :type elements: list of int, float or str
        :type min_size: int
        :type max_size: int, optional
        :raises ValueError: if the elements or the sizes are not valid.
        """
        subset_definition = self._definition_class(SubsetDefinition, frozenset)
        self._core.define(name, subset_definition(elements, min_size, max_size))

    def define_group(self, name: str):
        """ It defines a **GROUP** variable receiving a name as its identifier, and a list with the categories that it will be able to have.

        :param name: The group name.
        :type name: str
        """
        base_definition = self._definition_class(BaseDefinition, dict)

        self._core.define(name, base_definition())

    def define_integer_in_group(self, group: str, name: str, min_value: int, max_value: int,
                                step: int | None = None, log: bool = False):
        """ It defines an **INTEGER** variable in an already defined group, receiving a name as its identifier, the minimum and maximum values that it will
        be able to have, and the step size to traverse the interval.

        :param group: The group name.
        :param name: The variable name.
        :param min_value: The minimum value.
        :param max_value: The maximum value.
        :param step: The step size.
        :type group: str
        :type name: str
        :type min_value: int
        :type max_value: int
        :type step: int
        :param log: Whether to search the variable on a logarithmic scale, defaults to False:
            drawn, mutated, crossed and modeled on the logarithm of its value, so that each
            order of magnitude weighs the same. It needs a positive minimum and no step.
        :type log: bool
        """
        group_def: BaseDefinition = _get_group_definition(
            group, _lookup(self._core, group))
        integer_definition = self._definition_class(IntegerDefinition, int)
        group_def.define(name, integer_definition(min_value, max_value, step, log=log))

    def define_real_in_group(self, group: str, name: str, min_value: float, max_value: float,
                             step: float | None = None, log: bool = False):
        """ It defines an **REAL** variable in an already defined group, receiving a name as its identifier, the minimum and maximum values that it will
        be able to have, and the step size to traverse the interval.

        :param group: The group name.
        :param name: The variable name.
        :param min_value: The minimum value.
        :param max_value: The maximum value.
        :param step: The step size.
        :type group: str
        :type name: str
        :type min_value: float
        :type max_value: float
        :type step: float
        :param log: Whether to search the variable on a logarithmic scale, defaults to False:
            drawn, mutated, crossed and modeled on the logarithm of its value, so that each
            order of magnitude weighs the same. It needs a positive minimum and no step.
        :type log: bool
        """
        group_def: BaseDefinition = _get_group_definition(
            group, _lookup(self._core, group))
        real_definition = self._definition_class(RealDefinition, float)
        group_def.define(name, real_definition(min_value, max_value, step, log=log))

    def define_categorical_in_group(self, group: str, name: str, categories: CatVal):
        """ It defines a **CATEGORICAL** variable in an already defined group, receiving a name as its identifier, and a list with the categories that it
        will be able to have.

        :param group: The group name.
        :param name: The variable name.
        :param categories: The list of categories.
        :type group: str
        :type name: str
        :type categories: list of int, float or str
        """
        group_def: BaseDefinition = _get_group_definition(
            group, _lookup(self._core, group))
        categorical_definition = self._definition_class(CategoricalDefinition, str)
        group_def.define(name, categorical_definition(categories))

    def link_variable_to_group(self, group: str, var: str, remember: bool = False):
        """ Include a defined variable to a defined group. Note that only one level of grouping is allowed.

        :param group: The group name.
        :param var: The variable name.
        :type group: str
        :type var: str
        :param remember: Whether the variable stays defined at the top level of the domain
            as well. False, the default, moves it; True links a copy of it.
        :type remember: bool, optional
        """
        group_def: BaseDefinition = _get_group_definition(
            group, _lookup(self._core, group))
        base_type: Base = _check_base_type(self._core, var, remember)
        group_def.define(var, base_type)

    def define_dynamic_structure(self, name: str, min_len: int, max_len: int, step_len: int | None = None,
                                 var: str | None = None, remember: bool = False):
        """ It defines an **DynamicStructure** variable receiving a name as its identifier, the minimum and maximum size that it will
        be able to have, and the step size to traverse the size.

        :param name: The variable name.
        :param min_len: The minimum length of the Structure.
        :param max_len: The maximum length of the Structure.
        :param step_len: The step size.
        :type name: str
        :type min_len: int
        :type max_len: int
        :type step_len: int
        :param var: The name of an already defined variable to use as the definition of the
            elements. None, the default, leaves it to a later ``set_structure_to_...`` call.
        :type var: str or None, optional
        :param remember: Whether the variable stays defined at the top level of the domain
            as well. False, the default, moves it; True links a copy of it.
        :type remember: bool, optional
        """
        base_type: Base | None = _get_base_type(self._core, var, remember)
        dynamic_structure_definition = self._definition_class(DynamicStructureDefinition, list, 'dynamic')
        self._core.define(name, dynamic_structure_definition(
            name, base_type, min_len, max_len, step_len))

    def define_static_structure(self, name: str, length: int,
                                var: str | None = None, remember: bool = False):
        """ It defines an **StaticStructure** variable receiving a name as its identifier, the size that it will
        have.

        :param name: The variable name.
        :param length: The length of the Structure.
        :type name: str
        :type length: int
        :param var: The name of an already defined variable to use as the definition of the
            elements. None, the default, leaves it to a later ``set_structure_to_...`` call.
        :type var: str or None, optional
        :param remember: Whether the variable stays defined at the top level of the domain
            as well. False, the default, moves it; True links a copy of it.
        :type remember: bool, optional
        """
        base_type: Base | None = _get_base_type(self._core, var, remember)
        static_structure_definition = self._definition_class(StaticStructureDefinition, list, 'static')
        self._core.define(name, static_structure_definition(
            name, base_type, length))

    def set_structure_to_integer(self, name: str, min_value: int, max_value: int, step: int | None = None,
                                 log: bool = False):
        """ It defines an **INTEGER** as the base type for a Static or Dynamic Structure, receiving the name of the structure, the minimum and maximum values that the values will
        be able to have, and the step size to traverse the interval.

        :param name: The structure name.
        :param min_value: The minimum value.
        :param max_value: The maximum value.
        :param step: The step size.
        :type name: str
        :type min_value: int
        :type max_value: int
        :type step: int
        :param log: Whether to search the variable on a logarithmic scale, defaults to False:
            drawn, mutated, crossed and modeled on the logarithm of its value, so that each
            order of magnitude weighs the same. It needs a positive minimum and no step.
        :type log: bool
        """
        structure: BaseStructureDefinition = _get_structure_definition(
            name, _lookup(self._core, name))
        integer_definition = self._definition_class(IntegerDefinition, int)
        structure.set_base(integer_definition(min_value, max_value, step, log=log))

    def set_structure_to_categorical(self, name: str, categories: CatVal):
        """ It defines an **CATEGORICAL** as the base type for a Static or Dynamic Structure, and a list with the categories that it
        will be able to have.

        :param name: The structure name.
        :param categories: The list of categories.
        :type name: str
        :type categories: list of int, float or str
        """
        structure: BaseStructureDefinition = _get_structure_definition(
            name, _lookup(self._core, name))
        categorical_definition = self._definition_class(CategoricalDefinition, str)
        structure.set_base(categorical_definition(categories))

    def set_structure_to_real(self, name: str, min_value: float, max_value: float,
                              step: float | None = None, log: bool = False):
        """ It defines an **REAL** as the base type for a Static or Dynamic Structure, receiving the name of the structure, the minimum and maximum values that the values will
        be able to have, and the step size to traverse the interval.

        :param name: The structure name.
        :param min_value: The minimum value.
        :param max_value: The maximum value.
        :param step: The step size.
        :type name: str
        :type min_value: float
        :type max_value: float
        :type step: float
        :param log: Whether to search the variable on a logarithmic scale, defaults to False:
            drawn, mutated, crossed and modeled on the logarithm of its value, so that each
            order of magnitude weighs the same. It needs a positive minimum and no step.
        :type log: bool
        """
        structure: BaseStructureDefinition = _get_structure_definition(
            name, _lookup(self._core, name))
        real_definition = self._definition_class(RealDefinition, float)
        structure.set_base(real_definition(min_value, max_value, step, log=log))

    def set_structure_to_variable(self, name: str, var: str, remember: bool = False):
        """ It sets an already defined variable as the definition of the elements of a static or dynamic structure.

        :param name: The structure name.
        :param var: The name of the variable to use as the definition of the elements.
        :type name: str
        :type var: str
        :param remember: Whether the variable stays defined at the top level of the domain
            as well. False, the default, moves it; True links a copy of it.
        :type remember: bool, optional
        """
        structure: BaseStructureDefinition = _get_structure_definition(
            name, _lookup(self._core, name))
        base_type: Base = _check_base_type(self._core, var, remember)
        structure.set_base(base_type)

    def set_structure_to_variables(self, name: str, variables: list[str], remember: bool = False):
        """ It gives every position of a static or dynamic structure a definition of its own, taken from
        already defined variables, one per position and in order. There must be as many variables as
        positions: the length of a static structure, the maximum length of a dynamic one. A dynamic
        structure then grows and shrinks at its end, so the element at position ``i`` always belongs to
        the ``i``-th variable.

        .. code-block:: python

            from metagen.framework import Domain

            domain = Domain()
            domain.define_dynamic_structure("layers", 1, 3)
            domain.define_integer("first", 1, 5)
            domain.define_integer("second", 6, 10)
            domain.define_integer("third", 11, 20)
            domain.set_structure_to_variables("layers", ["first", "second", "third"])

        :param name: The structure name.
        :param variables: The names of the variables that define each position, in order.
        :type name: str
        :type variables: list of str
        :param remember: Whether the variables stay defined at the top level of the domain
            as well. False, the default, moves them; True links a copy of each.
        :type remember: bool, optional
        :raises ValueError: if the number of variables is not the number of positions.
        """
        structure: BaseStructureDefinition = _get_structure_definition(
            name, _lookup(self._core, name))
        if len(variables) != structure.get_capacity():
            raise ValueError(
                f"[STRUCTURE definition error] The structure {name} has {structure.get_capacity()} "
                f"positions and {len(variables)} variables were given.")
        structure.set_positions([_check_base_type(self._core, var, remember) for var in variables])

    def set_condition(self, name: str, variable: str, values: list):
        """ It makes a variable active only when another one takes one of the given values, for a
        hyperparameter that only means something for some settings of another. While it is inactive,
        ``solution[name]`` returns None, the searches do not spend mutations on it and two solutions
        that differ only in it are the same solution. Its value is kept, so it comes back with a
        valid one when the variable becomes active again.

        .. code-block:: python

            from metagen.framework import Domain

            domain = Domain()
            domain.define_categorical("solver", ["adam", "sgd"])
            domain.define_real("momentum", 0.5, 0.99)
            domain.set_condition("momentum", "solver", ["sgd"])

        :param name: The conditional variable, defined at the top level of the domain.
        :param variable: The variable it depends on: an integer or a categorical one, at the top
            level, and not conditional itself.
        :param values: The values of ``variable`` that make ``name`` active.
        :type name: str
        :type variable: str
        :type values: list
        :raises ValueError: if the condition is not valid.
        """
        self._core.set_condition(name, variable, values)

    def get_core(self) -> BaseDefinition:
        """ It returns the core which contains the all the defined variables.
        """
        return self._core

    def _with_connector(self, connector: BaseConnector) -> "Domain":
        """
        A copy of the domain wired to another connector, for a metaheuristic that builds
        its solutions from types of its own; this domain is left as it was.
        """
        # TPE wrote the attribute of its copy itself (OF-10 of the independent audit).
        copied = deepcopy(self)
        copied._connector = connector
        return copied

    def get_connector(self) -> BaseConnector:
        """ It returns the defined connector for this domain. 
        """
        return self._connector

    def to_string(self, level: int) -> str:
        """ A textual description of the domain.

        :param level: The indentation level the description starts at.
        :type level: int
        """
        return self.get_core().to_string(level)

    def __str__(self) -> str:
        return self.get_core().to_string(0)

    def __repr__(self) -> str:
        return self.get_core().to_string(0)
