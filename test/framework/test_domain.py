"""Defining variables on a Domain: what is accepted, what is rejected, and what the
definition then reports. The cases come from the original CSV-driven tests, inlined."""
import pytest

from metagen.framework import Domain
from metagen.framework.domain import IntegerDefinition, RealDefinition
from metagen.framework.domain.literals import C as CATEGORICAL, I as INTEGER, R as REAL

INTEGER_RANGES = [
    ("I", 0, 100, None),
    ("I", -100, 100, None),
    ("I", -999999999999999999999, 999999999999999999999999, None),
    ("I", 0, 1, None),
    ("I", -1, 0, None),
    ("I", -10, 10, 2),
    ("I", -12, 12, 3),
    ("I", -12, 12, 4),
]

REAL_RANGES = [
    ("R", 0, 100, None),
    ("R", -100, 100, None),
    ("R", -999999999999, 999999999999, None),
    ("R", 0, 1, None),
    ("R", -1, 0, None),
    ("R", -10, 10, 2),
    ("R", -12, 12, 3),
    ("R", -12, 12, 4),
]

CATEGORIES = [
    ['C1', 'C2'],
    ['C1', 'C2', 'C3', 'C4'],
    ['C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7', 'C8', 'C9', 'C10', 'C11'],
]


@pytest.mark.parametrize("name,minimum,maximum,step", INTEGER_RANGES)
def test_an_integer_is_defined_with_its_range(name, minimum, maximum, step):
    domain = Domain()
    domain.define_integer(name, minimum, maximum, step)

    assert domain.get_core().is_variable(name)
    definition = domain.get_core().get(name)
    kind, low, high, _ = definition.get_attributes()
    assert (kind, low, high) == (INTEGER, minimum, maximum)
    if step is None:
        accepted = (minimum, maximum, (maximum - minimum) // 2, maximum - 1, minimum + 1)
    else:
        # With a step, the values on its grid from the minimum, and none between (F-75).
        accepted = (minimum, minimum + step, minimum + (maximum - minimum) // step * step)
        assert not definition.check_value(minimum + 1)
    for value in accepted:
        assert definition.check_value(value)
    assert not definition.check_value(minimum - 1)
    assert not definition.check_value(maximum + 1)


@pytest.mark.parametrize("name,minimum,maximum,step", REAL_RANGES)
def test_a_real_is_defined_with_its_range(name, minimum, maximum, step):
    domain = Domain()
    domain.define_real(name, minimum, maximum, step)

    assert domain.get_core().is_variable(name)
    definition = domain.get_core().get(name)
    kind, low, high, _ = definition.get_attributes()
    assert (kind, low, high) == (REAL, minimum, maximum)
    if step is None:
        accepted = (minimum, maximum, (maximum - minimum) // 2, maximum - 1, minimum + 1)
    else:
        # With a step, the values on its grid from the minimum, and none between (F-75).
        accepted = (minimum, minimum + step, minimum + (maximum - minimum) // step * step)
        assert not definition.check_value(minimum + 1)
    for value in accepted:
        assert definition.check_value(value)
    assert not definition.check_value(minimum - 0.001)
    assert not definition.check_value(maximum + 0.001)


@pytest.mark.parametrize("categories", CATEGORIES)
def test_a_categorical_is_defined_with_its_categories(categories):
    domain = Domain()
    domain.define_categorical("C", categories)

    definition = domain.get_core().get("C")
    kind, allowed = definition.get_attributes()
    assert (kind, allowed) == (CATEGORICAL, categories)
    for category in categories:
        assert definition.check_value(category)
        assert not definition.check_value(category + "$random_string%")


def test_an_undefined_variable_is_not_in_the_domain():
    domain = Domain()
    assert not domain.get_core().is_variable("nothing")
    with pytest.raises(KeyError):
        domain.get_core().get("nothing")


@pytest.mark.parametrize("definition,expected", [
    (IntegerDefinition(0, 10, 2), (0, 10, 2, False)),
    (IntegerDefinition(1, 1000, log=True), (1, 1000, None, True)),
    (RealDefinition(-1.5, 2.5, 0.5), (-1.5, 2.5, 0.5, False)),
    (RealDefinition(1e-4, 1.0, log=True), (1e-4, 1.0, None, True)),
])
def test_a_numeric_definition_names_its_bounds_and_survives_pickle(definition, expected):
    # The bounds by name, besides get_attributes: what the 2.0 definitions add.
    import pickle

    assert (definition.min_value, definition.max_value, definition.step, definition.log) == expected
    assert definition.get_attributes()[1:] == expected[:3]
    copy = pickle.loads(pickle.dumps(definition))
    assert copy.get_attributes() == definition.get_attributes() and copy.log == definition.log
    assert str(copy) == str(definition)


@pytest.mark.parametrize("definition", [IntegerDefinition(0, 10), RealDefinition(0.0, 1.0)])
@pytest.mark.parametrize("value", [10 ** 400, -10 ** 400])
def test_a_number_beyond_the_range_of_a_float_is_rejected(definition, value):
    # An int beyond what a float holds: the check said no for an integer variable in 1.x,
    # and the numeric definition shared by both raised OverflowError instead.
    assert definition.check_value(value) is False

