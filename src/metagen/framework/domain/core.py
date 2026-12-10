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

import math
import numbers
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Dict, Optional, Sized, Tuple, cast

from metagen.framework.domain.literals import (DF, METAGEN_TYPE, Attributes, C,
                                               CatAttr, CatVal, D, DefAttr,
                                               DefType, DymAttr, I, IntAttr,
                                               List, MetaVal, P, PermAttr, R, RealAttr, S,
                                               SB, StaAttr, StrBaseAttr, StrVal, SubAttr)
from metagen.framework.domain.preconditions import Messages, Preconditions


class Base(ABC):
    """
    Abstract base class for metagen definitions with a common interface.

    .. note::
        This class is abstract and should not be instantiated directly.

    """

    def __init__(self, meta_type: METAGEN_TYPE):
        """
        Initializes a new instance assigning the metagen internal type.

        :param meta_type: The metagen internal type.
        :type meta_type: METAGEN_TYPE
        """
        self._meta_type: METAGEN_TYPE = meta_type

    @abstractmethod
    def check_value(self, value: Any) -> bool:
        """
        Abstract method to check the validity of the values in the definition.

        :param value: The value to be checked.
        :type value: Any
        :return: True if the value is valid, False otherwise.
        :rtype: bool
        """
        pass

    @abstractmethod
    def get_attributes(self) -> Attributes:
        """
        Abstract method to obtain the internal attributes which constitutes the definition.

        :return: The internal attributes of the definition.
        :rtype: Attributes
        """
        pass

    def get_type(self) -> METAGEN_TYPE:
        """
        Return the kind of the definition, the first element of its attributes: one of
        ``"INTEGER"``, ``"REAL"``, ``"CATEGORICAL"``, ``"PERMUTATION"``, ``"SUBSET"``,
        ``"DEFINITION"``, ``"STATIC"`` and ``"DYNAMIC"``.

        :return: The kind of the definition.
        :rtype: METAGEN_TYPE
        """
        return self._meta_type


class _NumericDefinition(Base):
    """
    What an integer and a real definition share: a minimum, a maximum, an optional step from
    the minimum and an optional logarithmic scale. Each subclass checks its own values.
    """
    # IntegerDefinition and RealDefinition were the same hundred lines twice, and every change
    # to the numbers (F-58, F-75, the logarithmic scale) had to be made in both (O-10 and OF-16
    # of the independent audit). check_value stays in each subclass: written once here, with a
    # call per step, it was 1.5 to 1.7 times slower, on the path that EF-14 of the independent
    # audit had made fast, and NaN, which only a real can be, was tested on integers too, where
    # math.isnan overflowed beyond the range of a float (2.0.0 review, 10 dec 2026).

    def __init__(self, meta_type: METAGEN_TYPE, min_value: Any, max_value: Any, step: Any = None,
                 log: bool = False):
        self._check_range(min_value, max_value, step)
        Preconditions.log_scale(min_value, step, log)
        Base.__init__(self, meta_type)
        self._min_value = min_value
        self._max_value = max_value
        self._step = step
        self._log: bool = bool(log)

    def __setstate__(self, state: Dict[str, Any]) -> None:
        """
        Restore a definition from a pickle, including one written by a 1.x release, whose
        attributes carried the name of the class.

        :param state: The attributes of the pickled definition.
        :type state: dict
        """
        # In 1.x each class held its own private attributes (_IntegerDefinition__min_value...),
        # and a Domain pickled then loaded here and failed at its first use with an
        # AttributeError on a name the user never wrote.
        for prefix in ("_IntegerDefinition__", "_RealDefinition__"):
            for name in ("min_value", "max_value", "step", "log"):
                if prefix + name in state:
                    state["_" + name] = state.pop(prefix + name)
        # The releases before the logarithmic scale pickled no log.
        state.setdefault("_log", False)
        self.__dict__.update(state)

    @staticmethod
    @abstractmethod
    def _check_range(min_value: Any, max_value: Any, step: Any) -> None:
        """
        Refuse a minimum, maximum and step that do not make a range of this kind of number.

        :param min_value: The minimum of the range.
        :param max_value: The maximum of the range.
        :param step: The step of the grid, or None.
        :raises ValueError: if they do not make a range of this kind of number.
        """

    @property
    def min_value(self) -> Any:
        """
        The smallest value the variable takes.

        :return: The minimum: an int for an integer, and the number it was
            defined with, an int or a float, for a real.
        """
        return self._min_value

    @property
    def max_value(self) -> Any:
        """
        The largest value the variable takes.

        :return: The maximum: an int for an integer, and the number it was
            defined with, an int or a float, for a real.
        """
        return self._max_value

    @property
    def step(self) -> Any:
        """
        The step of the grid of values, from the minimum, or None for every value of the range.

        :return: The step, of the same kind as the bounds, or None.
        """
        return self._step

    @property
    def log(self) -> bool:
        """
        Whether the variable is searched on a logarithmic scale: drawn, mutated, crossed
        and modeled on the logarithm of its value, so that each order of magnitude of
        the range weighs the same.

        :return: True on a logarithmic scale.
        :rtype: bool
        """
        return self._log

    def get_attributes(self) -> Any:
        """
        Returns the type, the minimum, the maximum and the step of the definition.

        :return: A tuple with the type, minimum value, maximum value and step value.
        """
        return self._meta_type, self._min_value, self._max_value, self._step

    def __str__(self):
        """
        Returns a string representation of the definition: its type and its attributes.

        :return: A string representation of the definition.
        :rtype: str
        """
        return "[" + super().get_type() + "] " + "{Minimum = " + str(self._min_value) + \
            ", Maximum = " + str(self._max_value) + \
            ", Step = " + str(self._step) + (", Log" if self._log else "") + "}"


class IntegerDefinition(_NumericDefinition):
    """
    Represents an integer type with defined minimum, maximum and step values.

    :param min_value: The minimum value allowed for the integer type.
    :type min_value: int
    :param max_value: The maximum value allowed for the integer type.
    :type max_value: int
    :param step: The step value for the integer type. Defaults to None if not provided.
    :type step: int or None
    :param log: Whether to search the integer on a logarithmic scale, defaults to False; it
        needs a positive minimum and no step.
    :type log: bool

    :raises ValueError: If the `min_value`, `max_value` or `step` values do not meet the integer range requirements.

    :return: An instance of the IntegerDefinition class.
    :rtype: IntegerDefinition
    """

    def __init__(self, min_value: int, max_value: int, step: int | None = None, log: bool = False):
        """
        Initializes an instance of the IntegerDefinition class with the provided minimum, maximum and step values.

        :param min_value: The minimum value allowed for the integer type.
        :type min_value: int
        :param max_value: The maximum value allowed for the integer type.
        :type max_value: int
        :param step: The step value for the integer type. Defaults to None if not provided.
        :type step: int or None
        :param log: Whether to search the integer on a logarithmic scale, defaults to False.
        :type log: bool

        :raises ValueError: If the `min_value`, `max_value` or `step` values do not meet the integer range requirements.
        """
        super().__init__(I, min_value, max_value, step, log)

    @staticmethod
    def _check_range(min_value: Any, max_value: Any, step: Any) -> None:
        Preconditions.Integer.range(min_value, max_value, step)

    def check_value(self, value: Any) -> bool:
        """
        Checks if the provided value is a valid integer of the definition: an integer, within
        its range and on the grid of its step.

        :param value: The value to be checked.
        :type value: Any
        :return: True if the value is valid, False otherwise.
        :rtype: bool
        """
        # numbers.Integral rather than int, so that a numpy integer counts, and bool ruled out
        # explicitly, since it is a subclass of int and True passed as a valid integer (A-08).
        # type(value) is int first: the check against the abstract class is several times
        # slower, and an int is what the mutation and the draws give (EF-14 of the independent audit).
        if type(value) is not int and (isinstance(value, bool) or not isinstance(value, numbers.Integral)):
            return False
        numeric = int(value)
        if numeric < self._min_value or numeric > self._max_value:
            return False
        # On the grid of the step, from the minimum: with a step of 5 from 0, 3 was taken and
        # reached the user's fitness function (F-75).
        return self._step is None or (numeric - self._min_value) % self._step == 0

    def get_attributes(self) -> IntAttr:
        """
        Returns the integer attributes of the IntegerDefinition instance.

        :return: A tuple containing the integer type, minimum value, maximum value and step value of the IntegerDefinition instance.
        :rtype: IntAttr
        """
        # Built here rather than by the parent: through super() it took three times as long.
        attributes: IntAttr = (I, self._min_value, self._max_value, self._step)
        return attributes


class RealDefinition(_NumericDefinition):
    """
    Represents a real number type with defined minimum, maximum and step values.

    :param min_value: The minimum value allowed for the real number type.
    :type min_value: float
    :param max_value: The maximum value allowed for the real number type.
    :type max_value: float
    :param step: The step value for the real number type. Defaults to None if not provided.
    :type step: float or None
    :param log: Whether to search the real on a logarithmic scale, defaults to False; it
        needs a positive minimum and no step.
    :type log: bool

    :raises ValueError: If the `min_value`, `max_value` or `step` values do not meet the real number range requirements.

    :return: An instance of the RealDefinition class.
    :rtype: RealDefinition
    """

    def __init__(self, min_value: float, max_value: float, step: float | None = None, log: bool = False):
        """
        Initializes an instance of the RealDefinition class with the provided minimum, maximum and step values.

        :param min_value: The minimum value allowed for the real number type.
        :type min_value: float
        :param max_value: The maximum value allowed for the real number type.
        :type max_value: float
        :param step: The step value for the real number type. Defaults to None if not provided.
        :type step: float or None
        :param log: Whether to search the real on a logarithmic scale, defaults to False.
        :type log: bool

        :raises ValueError: If the `min_value`, `max_value` or `step` values do not meet the real number range requirements.
        """
        super().__init__(R, min_value, max_value, step, log)

    @staticmethod
    def _check_range(min_value: Any, max_value: Any, step: Any) -> None:
        Preconditions.Real.range(min_value, max_value, step)

    def check_value(self, value: Any) -> bool:
        """
        Checks if the provided value is a valid real of the definition: a number, within its
        range and on the grid of its step.

        :param value: The value to be checked.
        :type value: Any
        :return: True if the value is valid, False otherwise.
        :rtype: bool
        """
        # numbers.Real rather than float: isinstance(1, float) is False, so a real variable
        # rejected 1, and a numpy float32 too; bool ruled out as for an integer (A-08). A float
        # or an int first, for speed (EF-14 of the independent audit).
        if type(value) is not float and type(value) is not int \
                and (isinstance(value, bool) or not isinstance(value, numbers.Real)):
            return False
        try:
            numeric = float(value)
        except OverflowError:
            # An integer beyond the range of a float is beyond any range a real can have.
            return False
        # NaN is no number of any range: every comparison with it is false, so it passed (F-75).
        if math.isnan(numeric) or numeric < self._min_value or numeric > self._max_value:
            return False
        if self._step is None:
            return True
        # On the grid of the step, from the minimum, up to the rounding of the division: with a
        # step of 0.25, 0.3 was taken (F-75).
        position = (numeric - self._min_value) / self._step
        return abs(position - round(position)) <= 1e-9 * max(1.0, abs(position))

    def get_attributes(self) -> RealAttr:
        """
        Returns the real number attributes of the RealDefinition instance.

        :return: A tuple containing the real number type, minimum value, maximum value and step value of the RealDefinition instance.
        :rtype: RealAttr
        """
        attributes: RealAttr = (R, self._min_value, self._max_value, self._step)
        return attributes


class CategoricalDefinition(Base):
    """
    Represents a categorical attribute with a set of allowed categories.

    :param categories: a list or set of allowed categories.
    :type categories: CatVal
    :raises ValueError: if `categories` is empty or not a list or set.
    :return: An instance of the CategoricalDefinition class.
    :rtype: CategoricalDefinition
    """

    def __init__(self, categories: CatVal):
        """
        Initialize the CategoricalDefinition instance.

        :param categories: a list or set of allowed categories.
        :type categories: CatVal
        :raises ValueError: if `categories` is empty or not a list or set.
        """
        Preconditions.Categorical.categories(categories)
        Base.__init__(self, C)
        self.__categories: CatVal = categories

    def get_attributes(self) -> CatAttr:
        """
        Return the categorical type `C` and the allowed categories `__categories`.

        :return: a tuple containing the categorical type `C` and the allowed categories `__categories`.
        :rtype: CatAttr
        """
        return C, self.__categories

    def check_value(self, value: Any) -> bool:
        """
        Check if the given value is in the allowed categories.

        :param value: the value to be checked.
        :type value: Any
        :return: True if the value is in the allowed categories, False otherwise.
        :rtype: bool
        """
        res: bool = True

        if value not in self.__categories:
            res = False
        return res

    def __str__(self):
        return "[" + super().get_type() + "] " + "{Values = " + str(self.__categories) + "}"


class PermutationDefinition(Base):
    """
    An ordering of a fixed set of distinct elements: every value holds each of them
    exactly once, in some order, such as a route through eight cities.

    :param elements: The elements to order, distinct and of one type.
    :type elements: CatVal
    :raises ValueError: if the elements are fewer than two, repeat, or mix types.
    """

    def __init__(self, elements: CatVal):
        Preconditions.Categorical.categories(elements)
        if len(elements) < 2:
            raise ValueError("[PERMUTATION definition error] A permutation needs at least two elements.")
        Base.__init__(self, P)
        self.__elements: CatVal = cast(CatVal, list(elements))

    def get_attributes(self) -> PermAttr:
        """
        The permutation type ``P`` and the elements, in the order they were given.

        :return: A tuple with the type and the elements.
        :rtype: PermAttr
        """
        return P, self.__elements

    def check_value(self, value: Any) -> bool:
        """
        Whether a value is an ordering of the elements: a list or a tuple holding each
        of them exactly once.

        :param value: The value to check.
        :type value: Any
        :return: True if the value is a valid ordering, otherwise False.
        :rtype: bool
        """
        if not isinstance(value, (list, tuple)) or len(value) != len(self.__elements):
            return False
        try:
            return set(value) == set(self.__elements) and len(set(value)) == len(value)
        except TypeError:
            return False

    def __str__(self):
        return "[" + super().get_type() + "] " + "{Elements = " + str(self.__elements) + "}"



class SubsetDefinition(Base):
    """
    A selection of some of a fixed set of distinct elements, between a minimum and a
    maximum number of them, such as the features a model uses or the items that go
    into a knapsack. A value holds each chosen element once, in the order the elements
    were given.

    :param elements: The elements to choose from, distinct and of one type.
    :type elements: CatVal
    :param min_size: The fewest elements a value may hold, zero or more.
    :type min_size: int
    :param max_size: The most elements a value may hold; None means all of them.
    :type max_size: int or None
    :raises ValueError: if the elements are empty, repeat or mix types, or the sizes
        are not ``0 <= min_size <= max_size <= len(elements)``.
    """

    # Beyond this many elements, printing the definition gives their count instead.
    _SHOWN_ELEMENTS: int = 20

    def __init__(self, elements: CatVal, min_size: int = 1, max_size: Optional[int] = None) -> None:
        try:
            Preconditions.Categorical.categories(elements)
        except ValueError:
            raise ValueError("[SUBSET definition error] The elements must be a non-empty list of distinct "
                             "values of one type: int, float or str.") from None
        size = len(elements)
        max_size = size if max_size is None else max_size
        for name, bound in (("minimum", min_size), ("maximum", max_size)):
            if not isinstance(bound, numbers.Integral) or isinstance(bound, bool):
                raise ValueError(f"[SUBSET definition error] The {name} size {bound!r} must be an integer.")
        if not 0 <= min_size <= max_size <= size:
            raise ValueError(f"[SUBSET definition error] The sizes must satisfy 0 <= minimum ({min_size}) "
                             f"<= maximum ({max_size}) <= number of elements ({size}).")
        Base.__init__(self, SB)
        self.__elements: CatVal = cast(CatVal, list(elements))
        self.__min_size: int = int(min_size)
        self.__max_size: int = int(max_size)
        self.__positions: Dict[Any, int] = {element: position for position, element in enumerate(elements)}
        self.__kind: type = type(elements[0])

    def __deepcopy__(self, memo: Dict[int, Any]) -> SubsetDefinition:
        # A definition never changes once built, so a copy of a solution can share it.
        # Copying it copied every element, thousands for the genes of a dataset, for
        # every variable of every child a genetic algorithm breeds.
        return self

    def get_attributes(self) -> SubAttr:
        """
        The subset type ``SB``, the elements, in the order they were given, and the
        minimum and maximum sizes.

        :return: A tuple with the type, the elements and the two sizes.
        :rtype: SubAttr
        """
        return SB, self.__elements, self.__min_size, self.__max_size

    def position(self, element: Any) -> int:
        """
        Where an element sits among the elements of the definition.

        :param element: One of the elements.
        :type element: Any
        :return: Its position, from zero.
        :rtype: int
        :raises KeyError: if it is not one of the elements.
        """
        return self.__positions[element]

    def canonical(self, value: Any) -> List[Any]:
        """
        A valid value as a list of the definition's own elements, in their order: a
        numpy scalar or an int standing for a float element comes back as the element.

        :param value: A list, tuple, set or frozenset the definition accepts.
        :type value: Any
        :return: The same elements, ordered as in the definition.
        :rtype: list
        """
        return [self.__elements[position] for position in sorted(self.__positions[member] for member in value)]

    def check_value(self, value: Any) -> bool:
        """
        Whether a value is a valid selection: a list, tuple, set or frozenset of
        elements of the definition, none repeated, holding between the minimum and the
        maximum number of them.

        :param value: The value to check.
        :type value: Any
        :return: True if the value is a valid selection, otherwise False.
        :rtype: bool
        """
        if not isinstance(value, (list, tuple, set, frozenset)):
            return False
        if not self.__min_size <= len(value) <= self.__max_size:
            return False
        try:
            members = set(value)
        except TypeError:
            return False
        return len(members) == len(value) and all(
            member in self.__positions and self._of_the_elements_kind(member) for member in members)

    def _of_the_elements_kind(self, member: Any) -> bool:
        # A dict finds True under 1 and 1.0 under 1, so membership alone would take a
        # bool or a float for an integer element. The same rules as the numeric
        # definitions: an integer takes any integral but a bool, a real any real number
        # but a bool, which is how an int or a numpy scalar stands for a float element.
        if type(member) is self.__kind:      # the common case, without the abstract checks below
            return True
        if issubclass(self.__kind, bool):
            return isinstance(member, bool)
        if isinstance(member, bool) or type(member).__name__ == "bool_":
            return False
        if issubclass(self.__kind, int):
            return isinstance(member, numbers.Integral)
        if issubclass(self.__kind, float):
            return isinstance(member, numbers.Real)
        return isinstance(member, str)

    def __str__(self) -> str:
        if len(self.__elements) <= self._SHOWN_ELEMENTS:
            elements = str(self.__elements)
        else:
            elements = f"{len(self.__elements)} ({self.__elements[0]!r} ... {self.__elements[-1]!r})"
        return ("[" + super().get_type() + "] " + "{Elements = " + elements
                + ", Size = [" + str(self.__min_size) + ", " + str(self.__max_size) + "]}")

class BaseDefinition(Base):
    """
    The BaseDefinition class represents a definition of a set of variables.

    :return: An instance of the BaseDefinition class.

    """

    def __init__(self):
        """
        Initializes a new instance of the BaseDefinition class.
        """
        super().__init__(DF)
        self.__var_list: List[str] = []
        self.__value: Dict[str, Base] = {}
        # A conditional variable's name -> (the variable it depends on, the values of
        # that variable that make it active).
        self.__conditions: Dict[str, Tuple[str, List[Any]]] = {}

    def __is_not_defined(self, name: str):
        """
        Helper function to check whether a variable is not defined.

        :param name: A string representing the name of the variable.
        """
        if self.is_variable(name):
            raise ValueError(Messages.definition(name, "d_a"))

    def check_value(self, value: Any) -> bool:
        """
        Checks whether a given value is valid based on the current definition.

        :param value: A dictionary representing the variable and its value.

        :return: A boolean indicating whether the given value is valid based on the current definition.
        """
        # Not a mapping is not a value of a group: asking it for its keys raised AttributeError
        # where the error documented is ValueError (F-74).
        if not isinstance(value, Mapping):
            return False
        res: bool = True
        names: List[str] = list(value.keys())
        i: int = 0
        while res and i < len(names):
            if names[i] not in self.__value.keys():
                res = False
            else:
                value_to_check = value[names[i]]
                res = self.__value[names[i]].check_value(value_to_check)
            i += 1
        return res

    def get_attributes(self) -> DefAttr:
        """
        Returns the attributes of the current definition.

        :return: A tuple containing the type and attributes of the current definition.
        """
        attr: Dict = {}
        for k, v in self.__value.items():
            attr[k] = v.get_attributes()
        return DF, attr

    def define(self, name: str, definition: Base):
        """
        Defines a new variable and its definition.

        :param name: A string representing the name of the variable.
        :param definition: An instance of a Base class representing the definition of the variable.
        """
        self.__is_not_defined(name)
        self.__var_list.append(name)
        self.__value[name] = definition

    def delete(self, name: str):
        """
        Deletes a variable from the current definition.

        :param name: A string representing the name of the variable.
        :raises ValueError: if the variable takes part in a condition.
        """
        if name in self.__conditions or any(variable == name for variable, _ in self.__conditions.values()):
            raise ValueError(f"[DEFINITION error] The variable {name} takes part in a condition "
                             f"and cannot be moved or deleted.")
        self.__var_list.remove(name)
        del self.__value[name]

    def get(self, name: str) -> Base:
        """
        Returns the definition of a variable.

        :param name: A string representing the name of the variable.

        :return: An instance of a Base class representing the definition of the variable.
        """
        return self.__value[name]

    def check(self, name: str, value: MetaVal) -> bool:
        """
        Checks whether a given value is valid for a variable.

        :param name: A string representing the name of the variable.
        :param value: A value representing the value of the variable.

        :return: A boolean indicating whether the given value is valid for the variable.
        """
        return self.__value[name].check_value(value)

    def set_condition(self, name: str, variable: str, values: List[Any]) -> None:
        """
        Make a variable active only when another one takes one of the given values.

        :param name: The conditional variable.
        :type name: str
        :param variable: The variable it depends on, an integer or a categorical one.
        :type variable: str
        :param values: The values of ``variable`` that make ``name`` active.
        :type values: list
        :raises ValueError: if either variable is not defined, if ``variable`` is not an
            integer or a categorical one, if a value is not valid for it, or if the
            condition would chain with another one.
        """
        for defined in (name, variable):
            if not self.is_variable(defined):
                raise ValueError(Messages.definition(defined, "d_n"))
        if name == variable:
            raise ValueError(f"[DEFINITION error] The variable {name} cannot depend on itself.")
        controller = self.__value[variable]
        if not isinstance(controller, (IntegerDefinition, CategoricalDefinition)):
            raise ValueError(f"[DEFINITION error] The variable {variable} must be an integer or a "
                             f"categorical variable for {name} to depend on it.")
        if not isinstance(values, list) or not values:
            raise ValueError(f"[DEFINITION error] The values that make {name} active must be a "
                             f"non-empty list.")
        invalid = [value for value in values if not controller.check_value(value)]
        if invalid:
            raise ValueError(f"[DEFINITION error] The values {invalid} are not valid for the "
                             f"variable {variable}.")
        if name in self.__conditions:
            raise ValueError(f"[DEFINITION error] The variable {name} already has a condition.")
        if variable in self.__conditions or any(other == name for other, _ in self.__conditions.values()):
            raise ValueError(f"[DEFINITION error] A condition cannot depend on a conditional "
                             f"variable: {name} and {variable} would chain.")
        self.__conditions[name] = (variable, list(values))

    def get_condition(self, name: str) -> Tuple[str, List[Any]] | None:
        """
        The condition of a variable, if it has one.

        :param name: The name of the variable.
        :type name: str
        :return: The variable it depends on and the values that make it active, or None.
        :rtype: tuple or None
        """
        return self.__conditions.get(name)

    def is_variable(self, name: str) -> bool:
        """
        Check if a variable with the given name exists in the definition.

        :param name: The name of the variable to check.
        :type name: str
        :return: True if the variable exists, False otherwise.
        :rtype: bool
        """
        return name in self.__value.keys()

    def variable_list(self) -> List[str]:
        """
        Get a list of all variable names defined in the definition.

        :return: A list of all variable names.
        :rtype: List[str]
        """

        return self.__var_list

    def __str__(self):
        """
        Get a string representation of the definition.

        :return: A string representation of the definition.
        :rtype: str
        """
        return self.to_string(0)

    def to_string(self, level: int) -> str:
        """
        Get a string representation of the definition at the given level of indentation.

        :param level: The level of indentation to use.
        :type level: int
        :return: A string representation of the definition.
        :rtype: str
        """
        res: str = ""
        cnt: int = 1
        if level == 0:
            res += "[DEF]\n"
        for k, v in self.__value.items():
            for _ in range(0, level):
                res += "\t"
            res += "\t" + k
            if isinstance(v, BaseDefinition):
                res += ": [DEF]\n" + v.to_string(level + 1)
            else:
                res += ": " + v.__str__()
            if k in self.__conditions:
                variable, values = self.__conditions[k]
                res += " {Active if " + variable + " in " + str(values) + "}"
            if cnt != len(self.__value.items()):
                res += "\n"
            cnt += 1
        return res


class Definition(BaseDefinition):
    """
    A Definition is a named collection of variables with their respective definitions.

    Inherits from BaseDefinition.

    :param name: A string representing the name of the definition.
    """

    def __init__(self, name: str):
        """
        Initializes a Definition instance with the specified name.

        :param name: A string representing the name of the definition.
        """
        super().__init__()
        self.__name: str = name

    def __str__(self):
        """
        Returns a string representation of the Definition instance.

        :return: A string representation of the Definition instance.
        """
        return self.__name + ":\n" + super().__str__()

    def get_name(self) -> str:
        """
        Returns the name of the Definition instance.

        :return: A string representing the name of the Definition instance.
        """
        return self.__name

    def get_definition(self) -> DefType:
        """
        Returns a dictionary representing the attributes of the Definition instance.

        :return: A dictionary representing the attributes of the Definition instance.
        """
        return {self.__name: super().get_attributes()}


class BaseStructureDefinition(ABC):
    """
    A base abstract class that defines the structure of a definition
    with a base type.

    The elements of a structure share one definition, its base, unless the
    structure is positional: then every position has a definition of its own, set
    with :py:meth:`set_positions`, and element ``i`` is always checked, built and
    mutated against the definition of position ``i``.

    :param base: An instance of a base type.
    """

    def __init__(self, base: Base | None):
        self.__base: Base | None = base
        self.__positions: list[Base] | None = None

    def __base_type_defined(self):
        """
        Private method to check if the base type is defined.
        """
        if self.__base is None and self.__positions is None:
            raise ValueError(Messages.BASE_TYPE_NOT_DEFINED)

    @abstractmethod
    def check_length(self, value: Sized) -> bool:
        """
        Abstract method to check if the value has the correct length.

        :param value: The value to check the length for.
        :return: True if the length is correct, otherwise False.
        """
        pass

    @abstractmethod
    def get_capacity(self) -> int:
        """
        The largest number of elements the structure can hold: its length when it is
        static, its maximum length when it is dynamic.

        :return: The number of positions of the structure.
        :rtype: int
        """
        pass

    def check_value(self, value: Any) -> bool:
        """
        Check if the value is valid in the definition.

        :param value: The value to check.
        :return: True if the value is valid, otherwise False.
        """
        self.__base_type_defined()
        res: bool = True
        if not self.check_length(value):
            res = False
        else:
            i: int = 0
            while res and i < len(value):
                value_to_check = value[i]
                res = self.get_base(i).check_value(value_to_check)
                i += 1
        return res

    def get_base(self, index: int | None = None) -> Base:
        """
        Get the definition of the elements, or of the element at a position.

        :param index: The position whose definition is wanted. A positional structure
            needs it; for any other, every position has the base as its definition
            and the index can be left out.
        :type index: int or None, optional
        :return: The base type, or the definition of the position.
        :raises ValueError: if the structure is positional and no index is given.
        """
        self.__base_type_defined()
        if self.__positions is not None:
            if index is None:
                raise ValueError("A positional structure has a definition per position: "
                                 "pass the index of the position.")
            return self.__positions[index]
        return cast(Base, self.__base)

    def set_base(self, base: Base) -> None:
        """
        Set the base type, the definition every element shares. It replaces the
        definitions per position, if the structure had them.

        :param base: The base type to set.
        """
        self.__base = base
        self.__positions = None

    def set_positions(self, positions: list[Base]) -> None:
        """
        Give every position of the structure a definition of its own. There must be
        one per position the structure can hold: its length when static, its maximum
        length when dynamic. A dynamic structure then grows and shrinks at its end,
        so the element at position ``i`` always belongs to definition ``i``.

        :param positions: The definition of each position, in order.
        :type positions: list of Base
        :raises ValueError: if the number of definitions is not the number of positions.
        """
        if len(positions) != self.get_capacity():
            raise ValueError(
                f"[STRUCTURE definition error] The structure has {self.get_capacity()} "
                f"positions and {len(positions)} definitions were given.")
        self.__positions = list(positions)
        self.__base = None

    def is_positional(self) -> bool:
        """
        Check whether every position has a definition of its own.

        :return: True if the structure is positional, otherwise False.
        """
        return self.__positions is not None

    def _base_attributes(self) -> StrBaseAttr:
        """
        The attributes of the base, or a tuple with those of each position.
        """
        self.__base_type_defined()
        if self.__positions is not None:
            return tuple(position.get_attributes() for position in self.__positions)
        return cast(Base, self.__base).get_attributes()

    def _base_description(self) -> str:
        """
        The base as text for the definition's own description, one line per
        position when the structure is positional.
        """
        self.__base_type_defined()
        if self.__positions is not None:
            return "\n" + "\n".join(f"  [{i}] {position}"
                                    for i, position in enumerate(self.__positions))
        base_type = cast(Base, self.__base)
        ext: str = "\n" if isinstance(base_type, BaseDefinition) else ""
        return ext + str(base_type)


class DynamicStructureDefinition(Base, BaseStructureDefinition):
    """
    A class representing a dynamic structure definition.

    :param name: A string representing the name of the dynamic structure definition.
    :type name: str
    :param base: A Base representing the base type of the dynamic structure definition.
    :type base: Base or None
    :param min_length: An integer representing the minimum length of the dynamic structure definition.
    :type min_length: int
    :param max_length: An integer representing the maximum length of the dynamic structure definition.
    :type max_length: int
    :param step_length: An optional integer representing the step length of the dynamic structure definition.
    :type step_length: int or None

    :raises ValueError: If the base type is not defined.
    """

    def __init__(self, name: str, base: Base | None,
                 min_length: int, max_length: int, step_length: int | None = None):
        """
        Initializes a DynamicStructureDefinition object with the given name, base type, minimum length,
        maximum length, and step length.

        :param name: A string representing the name of the dynamic structure definition.
        :type name: str
        :param base: A Base representing the base type of the dynamic structure definition.
        :type base: Base or None
        :param min_length: An integer representing the minimum length of the dynamic structure definition.
        :type min_length: int
        :param max_length: An integer representing the maximum length of the dynamic structure definition.
        :type max_length: int
        :param step_length: An optional integer representing the step length of the dynamic structure definition.
        :type step_length: int or None
        """
        Preconditions.Structure.range(min_length, max_length, step_length)
        Base.__init__(self, D)
        BaseStructureDefinition.__init__(self, base)
        self.__name: str = name
        self.__min_length: int = min_length
        self.__max_length: int = max_length
        self.__step_length: int | None = step_length

    def check_value(self, value: StrVal) -> bool:
        """
        Checks whether the given value is a valid dynamic structure definition.

        :param value: A string value to be checked.
        :type value: StrVal

        :return: A boolean value indicating whether the given value is a valid dynamic structure definition.
        :rtype: bool
        """
        return BaseStructureDefinition.check_value(self, value)

    def get_attributes(self) -> DymAttr:
        """
        Returns the attributes of the dynamic structure definition.

        :return: A tuple representing the attributes of the dynamic structure definition.
        :rtype: DymAttr
        """
        return D, self.__min_length, self.__max_length, \
            self.__step_length, self._base_attributes()

    def get_capacity(self) -> int:
        """
        The maximum length of the dynamic structure.

        :return: The maximum length.
        :rtype: int
        """
        return self.__max_length

    def check_length(self, value: Sized) -> bool:
        """
        Checks whether the length of the given value is one the dynamic structure
        definition allows: between the minimum and the maximum, and on the grid the
        step draws from the minimum.

        :param value: The value whose length is checked.
        :type value: Sized

        :return: Whether the length is allowed by this definition.
        :rtype: bool
        """
        # F-41: the step was ignored, so a length that initialize, mutate and the
        # crossover never produce was accepted by set.
        length = len(value)
        return (self.__min_length <= length <= self.__max_length
                and (length - self.__min_length) % (self.__step_length or 1) == 0)

    def __str__(self):
        """
        Returns a string representation of the dynamic structure definition.

        :return: A string representing the dynamic structure definition.
        :rtype: str
        """
        return self.__name + ": [" + super().get_type() + "] " + "{Min Length = " + str(self.__min_length) + \
            ", Max Length = " + str(self.__max_length) + ", Step = " + str(self.__step_length) + \
            ", Base Type = " + self._base_description() + "}"


class StaticStructureDefinition(Base, BaseStructureDefinition):
    """
    Class representing a static structure definition.

    :param name: Name of the structure definition.
    :type name: str
    :param base: Base type of the structure definition.
    :type base: Base or None
    :param length: Length of the structure definition.
    :type length: int

    """

    def __init__(self, name: str, base: Base | None, length: int):
        """Constructs a new StaticStructureDefinition object.

        :param name: Name of the structure definition.
        :type name: str
        :param base: Base type of the structure definition.
        :type base: Base or None
        :param length: Length of the structure definition.
        :type length: int
        """
        Preconditions.Structure.length(length)
        # S, not D: get_attributes already reports STATIC, so a static structure
        # used to print and identify itself as DYNAMIC (F-18).
        Base.__init__(self, S)
        BaseStructureDefinition.__init__(self, base)
        self.__name: str = name
        self.__length: int = length

    def check_value(self, value: StrVal) -> bool:
        """
        Checks if the given value is a valid value for this StaticStructureDefinition.

        :param value: The value to check.
        :type value: StrVal
        :return: True if the given value is valid for this StaticStructureDefinition, False otherwise.
        :rtype: bool
        """
        return BaseStructureDefinition.check_value(self, value)

    def get_attributes(self) -> StaAttr:
        """
        Gets the attributes of this StaticStructureDefinition.

        :return: The attributes of this StaticStructureDefinition.
        :rtype: Tuple[str, int, Dict[str, Any]]
        """
        return S, self.__length, self._base_attributes()

    def get_capacity(self) -> int:
        """
        The length of the static structure.

        :return: The length.
        :rtype: int
        """
        return self.__length

    def check_length(self, value: Sized) -> bool:
        """
        Checks if the given value has the correct length for this StaticStructureDefinition.

        :param value: The value to check.
        :type value: Sized
        :return: True if the given value has the correct length for this StaticStructureDefinition, False otherwise.
        :rtype: bool
        """
        return len(value) == self.__length

    def __str__(self):
        """
        Returns a string representation of this StaticStructureDefinition.

        :return: A string representation of this StaticStructureDefinition.
        :rtype: str
        """
        return self.__name + ": [" + super().get_type() + "] " \
            + "{Length = " + str(self.__length) + \
            ", Base Type =" + self._base_description() + "}"
