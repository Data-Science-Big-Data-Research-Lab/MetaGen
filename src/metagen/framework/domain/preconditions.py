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
import math
import warnings
import numbers
from itertools import pairwise
from typing import Any, Final, Literal, Tuple, final


@final
class Primitives:
    """Predicates on the shape of the values a definition is given."""

    @staticmethod
    def is_basic_value(value: Any) -> bool:
        """
        Whether a value is a single int, float or str.

        :param value: The value to check.
        :type value: Any
        :return: True if the value is an int, a float or a str, otherwise False.
        :rtype: bool
        """
        r = False
        if isinstance(value, (int, float, str)):
            r = True
        return r

    @staticmethod
    def is_categories_value(value: Any) -> bool:
        """
        Whether a value is a valid list of categories: a non-empty list of ints, floats or
        strs, all of the same type and without repeated values. A single category is valid.

        :param value: The value to check.
        :type value: Any
        :return: True if the value is a valid list of categories, otherwise False.
        :rtype: bool
        """
        # pairwise only compared adjacent items, so ["a", "b", "a"] passed and even
        # ["a", "b", "a", "b"] did. And len >= 2 forbade pinning a hyperparameter to a
        # single value, which is a legitimate thing to declare (F-17).
        if not isinstance(value, list) or not value:
            return False
        if not all(Primitives.is_basic_value(x) for x in value):
            return False
        if any(type(x) is not type(value[0]) for x in value):
            return False
        return len(set(value)) == len(value)

    @staticmethod
    def is_layer_value(value: Any) -> bool:
        """
        Whether a value is a dict whose keys are strs and whose values are ints, floats or strs.

        :param value: The value to check.
        :type value: Any
        :return: True if the value is such a dict, otherwise False.
        :rtype: bool
        """
        r = False
        if isinstance(value, dict):
            r = all(isinstance(k, str) and Primitives.is_basic_value(v)
                    for k, v in list(value.items()))
        return r

    @staticmethod
    def is_basic_vector_sequence_value(value: Any) -> bool:
        """Deprecated: it will be removed in version 2.0."""
        warnings.warn("Primitives.is_basic_vector_sequence_value is deprecated and will be removed in version 2.0.", DeprecationWarning, stacklevel=2)
        r = False
        if isinstance(value, list):
            r = all(type(x) == type(y) and Primitives.is_basic_value(x)
                    for x, y in pairwise(value))
        return r

    @staticmethod
    def is_layer_vector_sequence_value(value: Any) -> bool:
        """Deprecated: it will be removed in version 2.0."""
        warnings.warn("Primitives.is_layer_vector_sequence_value is deprecated and will be removed in version 2.0.", DeprecationWarning, stacklevel=2)
        r = False
        if isinstance(value, list):
            r = all(Primitives.is_layer_value(x) for x in value)
        return r


@final
class Messages:
    """
    The error messages of the definitions. The ``mode`` of each method names the kind of
    definition the message is about: ``"i"`` an integer, ``"r"`` a real and ``"s"`` a
    structure; ``"d_a"``, ``"d_n"``, ``"d_g"`` and ``"d_s"`` a variable that is already
    defined, not defined, not a group and not a structure.
    """

    @staticmethod
    def min_max(min_value: int | float, max_value: int | float, mode: Literal["i", "r", "s"]) -> str:
        """
        The message for a minimum that is not less than the maximum.

        :param min_value: The minimum given.
        :type min_value: int or float
        :param max_value: The maximum given.
        :type max_value: int or float
        :param mode: The kind of definition.
        :type mode: str
        :return: The message.
        :rtype: str
        """
        context = Messages.get_context(mode)
        return context[0] + " The minimum " + context[1] + " of the variable (" + str(min_value) \
            + ") must be less than the maximum one (" + str(max_value) + ")."

    @staticmethod
    def step_zero(mode: Literal["i", "r", "s"]) -> str:
        """
        The message for a step that is not greater than zero.

        :param mode: The kind of definition.
        :type mode: str
        :return: The message.
        :rtype: str
        """
        context = Messages.get_context(mode)
        return context[0] + " The " + context[1] + " must be greater than zero."

    @staticmethod
    def step(step: int | float, avg: int | float, mode: Literal["i", "r", "s"]) -> str:
        """
        The message for a step greater than half the width of the range.

        :param step: The step given.
        :type step: int or float
        :param avg: Half the width of the range, the largest step allowed.
        :type avg: int or float
        :param mode: The kind of definition.
        :type mode: str
        :return: The message.
        :rtype: str
        """
        context = Messages.get_context(mode)
        return context[0] + " The step value (" + str(step) \
            + ") of the variable must be less or equal than (maximum" \
            + context[1] + " - minimum " + context[1] + ") / 2 (" \
            + str(avg) + ")."

    @staticmethod
    def min_max_length(min_length: int, max_length: int) -> str:
        """
        The message for a structure whose minimum length is greater than its maximum one.

        :param min_length: The minimum length given.
        :type min_length: int
        :param max_length: The maximum length given.
        :type max_length: int
        :return: The message.
        :rtype: str
        """
        prefix, suffix = Messages.get_context("s")
        return prefix + " The minimum " + suffix + " of the variable (" + str(min_length) \
            + ") must be less than or equal to the maximum one (" + str(max_length) + ")."

    @staticmethod
    def negative_length(length: int) -> str:
        """
        The message for a structure whose minimum length is negative.

        :param length: The minimum length given.
        :type length: int
        :return: The message.
        :rtype: str
        """
        prefix, suffix = Messages.get_context("s")
        return prefix + " The minimum " + suffix + " of the variable (" \
            + str(length) + ") can not be negative."

    @staticmethod
    def not_positive_length(length: int) -> str:
        """
        The message for a structure whose length is not greater than zero.

        :param length: The length given.
        :type length: int
        :return: The message.
        :rtype: str
        """
        prefix, suffix = Messages.get_context("s")
        return prefix + " The " + suffix + " of the variable (" + str(length) \
            + ") must be greater than zero."

    NOT_CATEGORIES: Final = "The categories must be a list, have the same type (int, float or str) and can not " \
                            "contain repeated values"

    @staticmethod
    def definition(name: str, mode: Literal["i", "r", "s", "d_a", "d_n", "d_g", "d_s"]):
        """
        The message for a variable that is in the wrong state for the operation, such as one
        already defined (``"d_a"``), not defined (``"d_n"``), not a group (``"d_g"``) or not a
        structure (``"d_s"``).

        :param name: The name of the variable.
        :type name: str
        :param mode: The state of the variable.
        :type mode: str
        :return: The message.
        :rtype: str
        """
        context = Messages.get_context(mode)
        return context[0] + " The variable " + name + " is " + context[1] + "."

    BASE_TYPE_NOT_DEFINED: Final = "[STRUCTURE definition error] The Base Type is not defined yet."

    @staticmethod
    def get_context(mode: Literal["i", "r", "s", "d_a", "d_n", "d_g", "d_s"]) -> Tuple[str, str]:
        """
        The two parts a message is built from for a mode: the prefix that names the kind of
        error, such as ``"[INTEGER definition error]"``, and the word the message completes
        with: ``"value"`` for an integer or a real, ``"length"`` for a structure, and the
        state of the variable for the other modes.

        :param mode: The kind of definition, or the state of the variable.
        :type mode: str
        :return: The prefix and the word.
        :rtype: tuple(str, str)
        """
        prefix: str = "[STRUCTURE definition error]"
        suffix: str = "length"
        if mode == "i":
            prefix = "[INTEGER definition error]"
            suffix = "value"
        elif mode == "r":
            prefix = "[REAL definition error]"
            suffix = "value"
        # `mode in (...)`, not `mode == (...)`: comparing a str against a tuple is
        # always false, so every definition error came out with the STRUCTURE prefix
        # and "length" as its suffix — "The variable i is length." (F-16)
        elif mode in ("d_a", "d_n", "d_g", "d_s"):
            prefix = "[DEFINITION error]"
            if mode == "d_a":
                suffix = "already defined"
            elif mode == "d_n":
                suffix = "not defined"
            elif mode == "d_g":
                suffix = "not a group"
            elif mode == "d_s":
                suffix = "not a structure"
        return prefix, suffix


@final
class Preconditions:
    """
    The checks a definition runs on the values it is given. Each one returns nothing when
    the values are valid and raises a ``ValueError`` with a message that says what is wrong
    otherwise.
    """

    @staticmethod
    def length(value: int | float, mode: Literal["i", "r", "s"]):
        """
        Check that a step is greater than zero.

        :param value: The step.
        :type value: int or float
        :param mode: The kind of definition, for the message.
        :type mode: str
        :raises ValueError: If the step is zero or negative.
        """
        if value <= 0:
            raise ValueError(Messages.step_zero(mode))

    @final
    class Integer:
        """The checks of an integer definition."""

        @staticmethod
        def range(min_value: int, max_value: int, step: int | None):
            """
            Check the bounds and the step of an integer definition: all of them integers (a
            bool is not), the minimum less than the maximum, and the step, when there is one,
            greater than zero and not greater than half the width of the range, rounded down.

            :param min_value: The minimum value.
            :type min_value: int
            :param max_value: The maximum value.
            :type max_value: int
            :param step: The step, or None for no step.
            :type step: int or None
            :raises ValueError: If any of these conditions does not hold.
            """
            # Bounds and a step that are not integers were accepted and failed at the first
            # draw, inside randrange, without naming the variable (F-75).
            for name, number in (("minimum", min_value), ("maximum", max_value), ("step", step)):
                if number is not None and (isinstance(number, bool) or not isinstance(number, numbers.Integral)):
                    raise ValueError(f"[DEFINITION error] The {name} of an integer must be an integer, not {number!r}.")
            if min_value >= max_value:
                raise ValueError(Messages.min_max(min_value, max_value, "i"))
            if step is not None:
                avg = math.floor((max_value - min_value) / 2)
                Preconditions.length(step, "i")
                if step > avg:
                    raise ValueError(Messages.step(step, avg, "i"))

    @staticmethod
    def log_scale(min_value: float, step: float | None, log: bool):
        """
        Check that a variable searched on a logarithmic scale has a positive minimum and no
        step. Nothing is checked when ``log`` is False.

        :param min_value: The minimum value.
        :type min_value: int or float
        :param step: The step, or None for no step.
        :type step: int or float or None
        :param log: Whether the variable is searched on a logarithmic scale.
        :type log: bool
        :raises ValueError: If the scale is logarithmic and the minimum is not positive or
            there is a step.
        """
        if log and min_value <= 0:
            raise ValueError(f"[DEFINITION error] A logarithmic scale needs a positive minimum, not {min_value}.")
        if log and step is not None:
            raise ValueError("[DEFINITION error] A logarithmic scale takes no step.")

    @final
    class Real:
        """The checks of a real definition."""

        @staticmethod
        def range(min_value: float, max_value: float, step: float | None):
            """
            Check the bounds and the step of a real definition: all of them finite numbers (a
            bool is not), the minimum less than the maximum, and the step, when there is one,
            greater than zero and not greater than half the width of the range.

            :param min_value: The minimum value.
            :type min_value: float
            :param max_value: The maximum value.
            :type max_value: float
            :param step: The step, or None for no step.
            :type step: float or None
            :raises ValueError: If any of these conditions does not hold.
            """
            # NaN passed min >= max, and an infinite bound made every solution infinite (F-75).
            for name, number in (("minimum", min_value), ("maximum", max_value), ("step", step)):
                if number is not None and (isinstance(number, bool) or not isinstance(number, numbers.Real)
                                           or not math.isfinite(number)):
                    raise ValueError(f"[DEFINITION error] The {name} of a real must be a finite number, not {number!r}.")
            if min_value >= max_value:
                raise ValueError(Messages.min_max(min_value, max_value, "r"))
            if step is not None:
                avg = (max_value - min_value) / 2
                Preconditions.length(step, "r")
                if step > avg:
                    raise ValueError(Messages.step(step, avg, "r"))

    @final
    class Categorical:
        """The checks of a categorical definition."""

        @staticmethod
        def categories(value: Any):
            """
            Check that a value is a valid list of categories, as
            :py:meth:`Primitives.is_categories_value` defines it.

            :param value: The categories.
            :type value: Any
            :raises ValueError: If the value is not a valid list of categories.
            """
            if not Primitives.is_categories_value(value):
                raise ValueError(Messages.NOT_CATEGORIES)

    @final
    class Structure:
        """
        Length checks for the two structure definitions.

        Unlike Integer and Real, a minimum equal to the maximum is allowed here:
        it declares a structure of a fixed length, and check_length
        accepts it as ``min <= length <= max``.
        """
        # F-19: the structure definitions had no length checks at all.

        @staticmethod
        def length(length: int):
            """
            Check the length of a static structure: at least one.

            :param length: The length.
            :type length: int
            :raises ValueError: If the length is less than one.
            """
            if length < 1:
                raise ValueError(Messages.not_positive_length(length))

        @staticmethod
        def range(min_length: int, max_length: int, step_length: int | None):
            """
            Check the lengths of a dynamic structure: a minimum that is not negative and not
            greater than the maximum, and a step, when there is one, greater than zero.

            :param min_length: The minimum length.
            :type min_length: int
            :param max_length: The maximum length.
            :type max_length: int
            :param step_length: The step of the length, or None for no step.
            :type step_length: int or None
            :raises ValueError: If any of these conditions does not hold.
            """
            if min_length < 0:
                raise ValueError(Messages.negative_length(min_length))
            if min_length > max_length:
                raise ValueError(Messages.min_max_length(min_length, max_length))
            if step_length is not None:
                Preconditions.length(step_length, "s")
