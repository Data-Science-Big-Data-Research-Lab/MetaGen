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
from typing import Any, cast

from metagen.framework.domain import CategoricalDefinition

from .base import BaseType
from metagen.framework.rng import get_rng


class Categorical(BaseType):
    """A categorical variable of a solution, which holds one of the categories of its definition."""

    def __init__(self, definition: CategoricalDefinition, connector=None) -> None:
        """
        The Categorical class inherits from the BaseType class and represents a categorical variable.

        :param definition: An instance of CategoricalDefinition class representing the definition of the categorical variable.
        :type definition: CategoricalDefinition
        """

        super(Categorical, self).__init__(definition, connector)

    def check(self, value: Any) -> None:
        """
        Check if the input value is a valid Categorical value, according to the definition of the Categorical instance.

        :param value: The value to check.
        """

        definition = self.get_definition()

        if not definition.check_value(value):
            _, categories = definition.get_attributes()
            raise ValueError(
                f"The value provided must be a str in: {categories}")

    def get_definition(self) -> CategoricalDefinition:
        """
        The definition this variable was built from.

        Narrows what :py:meth:`~metagen.framework.solution.BaseType.get_definition`
        declares, which is the union of every definition and whose ``get_attributes``
        is therefore a union of tuples of two to five elements. Every unpacking here
        is of a fixed width, so without the narrowing none of them type-checks.

        :return: The definition of this variable.
        :rtype: CategoricalDefinition
        """
        return cast(CategoricalDefinition, super().get_definition())

    def initialize(self) -> None:
        """
        Initialize the categorical variable with a random category from the available categories.
        """
        _, categories = self.get_definition().get_attributes()
        random_category = get_rng().choice(categories)

        self.set(random_category)

    def mutate(self, alteration_limit: Any = None) -> None:
        """
        Modify the value of this Categorical instance to a random category from its definition, excluding its current value.
        """
        _, categories = self.get_definition().get_attributes()
        current_category = self.get()
        others = [category for category in categories if category != current_category]

        # A definition may legitimately hold a single category since F-17, and then
        # there is nothing to mutate to: choice([]) would raise.
        if not others:
            return

        self.set(get_rng().choice(others))

    def set(self, value: Any) -> None:
        """
        Sets the value of the categorical variable, after checking if the value is valid.

        :param value: The value to be set for the categorical variable.
        :type value: Any

        """
        self.check(value)
        super().set(value)
