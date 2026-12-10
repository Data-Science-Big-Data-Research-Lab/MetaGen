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


# A Domain and a Solution pickled by MetaGen 1.2.0, whose numeric definitions had no
# logarithmic scale, and by 1.9.0 (protocol 4, base64): integer "a" in [0, 10] step 2, real "c"
# in [0, 1] step 0.25 and categorical "k" in both, and real "b" in [0.001, 1] on a logarithmic
# scale in the second.
_PICKLED_BY_1_2_0 = (
    "gASVvgYAAAAAAACMGW1ldGFnZW4uZnJhbWV3b3JrLmZhY2FkZXOUjAZEb21haW6Uk5QpgZR9lCiMCl9jb25uZWN0b3KUjCVt"
    "ZXRhZ2VuLmZyYW1ld29yay5jb25uZWN0b3IuY29ubmVjdG9ylIwNQmFzZUNvbm5lY3RvcpSTlCmBlH2UKIwTX2RvbWFpbl90"
    "b19zb2x1dGlvbpR9lCiMHW1ldGFnZW4uZnJhbWV3b3JrLmRvbWFpbi5jb3JllIwOQmFzZURlZmluaXRpb26Uk5SMKG1ldGFn"
    "ZW4uZnJhbWV3b3JrLnNvbHV0aW9uLmJhc2Vfc29sdXRpb26UjAhTb2x1dGlvbpSTlGgNjBFJbnRlZ2VyRGVmaW5pdGlvbpST"
    "lIwobWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMuaW50ZWdlcpSMB0ludGVnZXKUk5RoDYwOUmVhbERlZmluaXRp"
    "b26Uk5SMJW1ldGFnZW4uZnJhbWV3b3JrLnNvbHV0aW9uLnR5cGVzLnJlYWyUjARSZWFslJOUaA2MFUNhdGVnb3JpY2FsRGVm"
    "aW5pdGlvbpSTlIwsbWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMuY2F0ZWdvcmljYWyUjAtDYXRlZ29yaWNhbJST"
    "lGgNjBpEeW5hbWljU3RydWN0dXJlRGVmaW5pdGlvbpSTlIwqbWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMuc3Ry"
    "dWN0dXJllIwJU3RydWN0dXJllJOUjAdkeW5hbWljlIaUaA2MGVN0YXRpY1N0cnVjdHVyZURlZmluaXRpb26Uk5RoJowGc3Rh"
    "dGljlIaUaA2MFVBlcm11dGF0aW9uRGVmaW5pdGlvbpSTlIwsbWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMucGVy"
    "bXV0YXRpb26UjAtQZXJtdXRhdGlvbpSTlGgNjBBTdWJzZXREZWZpbml0aW9ulJOUjCdtZXRhZ2VuLmZyYW1ld29yay5zb2x1"
    "dGlvbi50eXBlcy5zdWJzZXSUjAZTdWJzZXSUk5R1jBNfc29sdXRpb25fdG9fZG9tYWlulH2UKGgSaA9oF2gUaBxoGWghaB5o"
    "KGgjaCxoKmgxaC5oNmgzdYwUX3NvbHV0aW9uX3RvX2J1aWx0aW6UfZQoaBKMCGJ1aWx0aW5zlIwEZGljdJSTlGgXaDuMA2lu"
    "dJSTlGgcaDuMBWZsb2F0lJOUaCFoO4wDc3RylJOUaChoO4wEbGlzdJSTlGgsaEVoMWg7jAV0dXBsZZSTlGg2aDuMCWZyb3pl"
    "bnNldJSTlHWMFF9idWlsdGluX3RvX3NvbHV0aW9ulH2UKGg9aBJoP2gXaEFoHGhDaCFoRWgsaEdoMWhJaDZ1dWKMBV9jb3Jl"
    "lGgPKYGUfZQojApfbWV0YV90eXBllIwKREVGSU5JVElPTpSMGV9CYXNlRGVmaW5pdGlvbl9fdmFyX2xpc3SUXZQojAFhlIwB"
    "Y5SMAWuUZYwWX0Jhc2VEZWZpbml0aW9uX192YWx1ZZR9lChoU2gUKYGUfZQoaE+MB0lOVEVHRVKUjB1fSW50ZWdlckRlZmlu"
    "aXRpb25fX21pbl92YWx1ZZRLAIwdX0ludGVnZXJEZWZpbml0aW9uX19tYXhfdmFsdWWUSwqMGF9JbnRlZ2VyRGVmaW5pdGlv"
    "bl9fc3RlcJRLAnViaFRoGSmBlH2UKGhPjARSRUFMlIwaX1JlYWxEZWZpbml0aW9uX19taW5fdmFsdWWURwAAAAAAAAAAjBpf"
    "UmVhbERlZmluaXRpb25fX21heF92YWx1ZZRHP/AAAAAAAACMFV9SZWFsRGVmaW5pdGlvbl9fc3RlcJRHP9AAAAAAAAB1YmhV"
    "aB4pgZR9lChoT4wLQ0FURUdPUklDQUyUjCJfQ2F0ZWdvcmljYWxEZWZpbml0aW9uX19jYXRlZ29yaWVzlF2UKIwBeJSMAXmU"
    "ZXVidYwbX0Jhc2VEZWZpbml0aW9uX19jb25kaXRpb25zlH2UdWJ1YmgSKYGUfZQojAljb25uZWN0b3KUaAmMFV9Tb2x1dGlv"
    "bl9fZGVmaW5pdGlvbpRoTYwFdmFsdWWUfZQoaFNoFymBlH2UKIwVX0Jhc2VUeXBlX19kZWZpbml0aW9ulGhYaHFLCGhvaAl1"
    "YmhUaBwpgZR9lChodWheaHFHP9AAAAAAAABob2gJdWJoVWghKYGUfZQoaHVoZGhxaGpob2gJdWJ1jAdmaXRuZXNzlEd/8AAA"
    "AAAAAHVihpQu"
)

_PICKLED_BY_1_9_0 = (
    "gASVQAcAAAAAAACMGW1ldGFnZW4uZnJhbWV3b3JrLmZhY2FkZXOUjAZEb21haW6Uk5QpgZR9lCiMCl9jb25uZWN0b3KUjCVt"
    "ZXRhZ2VuLmZyYW1ld29yay5jb25uZWN0b3IuY29ubmVjdG9ylIwNQmFzZUNvbm5lY3RvcpSTlCmBlH2UKIwTX2RvbWFpbl90"
    "b19zb2x1dGlvbpR9lCiMHW1ldGFnZW4uZnJhbWV3b3JrLmRvbWFpbi5jb3JllIwOQmFzZURlZmluaXRpb26Uk5SMKG1ldGFn"
    "ZW4uZnJhbWV3b3JrLnNvbHV0aW9uLmJhc2Vfc29sdXRpb26UjAhTb2x1dGlvbpSTlGgNjBFJbnRlZ2VyRGVmaW5pdGlvbpST"
    "lIwobWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMuaW50ZWdlcpSMB0ludGVnZXKUk5RoDYwOUmVhbERlZmluaXRp"
    "b26Uk5SMJW1ldGFnZW4uZnJhbWV3b3JrLnNvbHV0aW9uLnR5cGVzLnJlYWyUjARSZWFslJOUaA2MFUNhdGVnb3JpY2FsRGVm"
    "aW5pdGlvbpSTlIwsbWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMuY2F0ZWdvcmljYWyUjAtDYXRlZ29yaWNhbJST"
    "lGgNjBpEeW5hbWljU3RydWN0dXJlRGVmaW5pdGlvbpSTlIwqbWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMuc3Ry"
    "dWN0dXJllIwJU3RydWN0dXJllJOUjAdkeW5hbWljlIaUaA2MGVN0YXRpY1N0cnVjdHVyZURlZmluaXRpb26Uk5RoJowGc3Rh"
    "dGljlIaUaA2MFVBlcm11dGF0aW9uRGVmaW5pdGlvbpSTlIwsbWV0YWdlbi5mcmFtZXdvcmsuc29sdXRpb24udHlwZXMucGVy"
    "bXV0YXRpb26UjAtQZXJtdXRhdGlvbpSTlGgNjBBTdWJzZXREZWZpbml0aW9ulJOUjCdtZXRhZ2VuLmZyYW1ld29yay5zb2x1"
    "dGlvbi50eXBlcy5zdWJzZXSUjAZTdWJzZXSUk5R1jBNfc29sdXRpb25fdG9fZG9tYWlulH2UKGgSaA9oF2gUaBxoGWghaB5o"
    "KGgjaCxoKmgxaC5oNmgzdYwUX3NvbHV0aW9uX3RvX2J1aWx0aW6UfZQoaBKMCGJ1aWx0aW5zlIwEZGljdJSTlGgXaDuMA2lu"
    "dJSTlGgcaDuMBWZsb2F0lJOUaCFoO4wDc3RylJOUaChoO4wEbGlzdJSTlGgsaEVoMWg7jAV0dXBsZZSTlGg2aDuMCWZyb3pl"
    "bnNldJSTlHWMFF9idWlsdGluX3RvX3NvbHV0aW9ulH2UKGg9aBJoP2gXaEFoHGhDaCFoRWgsaEdoMWhJaDZ1dWKMBV9jb3Jl"
    "lGgPKYGUfZQojApfbWV0YV90eXBllIwKREVGSU5JVElPTpSMGV9CYXNlRGVmaW5pdGlvbl9fdmFyX2xpc3SUXZQojAFhlIwB"
    "YpSMAWOUjAFrlGWMFl9CYXNlRGVmaW5pdGlvbl9fdmFsdWWUfZQoaFNoFCmBlH2UKGhPjAdJTlRFR0VSlIwdX0ludGVnZXJE"
    "ZWZpbml0aW9uX19taW5fdmFsdWWUSwCMHV9JbnRlZ2VyRGVmaW5pdGlvbl9fbWF4X3ZhbHVllEsKjBhfSW50ZWdlckRlZmlu"
    "aXRpb25fX3N0ZXCUSwKMF19JbnRlZ2VyRGVmaW5pdGlvbl9fbG9nlIl1YmhUaBkpgZR9lChoT4wEUkVBTJSMGl9SZWFsRGVm"
    "aW5pdGlvbl9fbWluX3ZhbHVllEc/UGJN0vGp/IwaX1JlYWxEZWZpbml0aW9uX19tYXhfdmFsdWWURz/wAAAAAAAAjBVfUmVh"
    "bERlZmluaXRpb25fX3N0ZXCUTowUX1JlYWxEZWZpbml0aW9uX19sb2eUiHViaFVoGSmBlH2UKGhPaGJoY0cAAAAAAAAAAGhk"
    "Rz/wAAAAAAAAaGVHP9AAAAAAAABoZol1YmhWaB4pgZR9lChoT4wLQ0FURUdPUklDQUyUjCJfQ2F0ZWdvcmljYWxEZWZpbml0"
    "aW9uX19jYXRlZ29yaWVzlF2UKIwBeJSMAXmUZXVidYwbX0Jhc2VEZWZpbml0aW9uX19jb25kaXRpb25zlH2UdWJ1YmgSKYGU"
    "fZQojAljb25uZWN0b3KUaAmMFV9Tb2x1dGlvbl9fZGVmaW5pdGlvbpRoTYwFdmFsdWWUfZQoaFNoFymBlH2UKIwVX0Jhc2VU"
    "eXBlX19kZWZpbml0aW9ulGhZaHZLCGh0aAl1YmhUaBwpgZR9lChoemhgaHZHP3fqlkOFIGNodGgJdWJoVWgcKYGUfZQoaHpo"
    "Z2h2Rz/gAAAAAAAAaHRoCXViaFZoISmBlH2UKGh6aGlodmhuaHRoCXVidYwHZml0bmVzc5RHf/AAAAAAAAB1YoaULg=="
)


@pytest.mark.parametrize("pickled,log", [(_PICKLED_BY_1_2_0, False), (_PICKLED_BY_1_9_0, True)],
                         ids=["1.2.0", "1.9.0"])
def test_a_domain_pickled_by_a_1x_release_loads_and_works(pickled, log):
    import base64
    import pickle

    from metagen.framework import Solution
    from metagen.framework.rng import set_seed

    domain, solution = pickle.loads(base64.b64decode("".join(pickled)))
    core = domain.get_core()
    assert core.get("a").get_attributes() == (INTEGER, 0, 10, 2)
    assert (core.get("c").min_value, core.get("c").max_value, core.get("c").step) == (0.0, 1.0, 0.25)
    assert str(core.get("a")) == "[INTEGER] {Minimum = 0, Maximum = 10, Step = 2}"
    assert core.get("c").check_value(0.75) and not core.get("c").check_value(0.3)
    if log:
        assert core.get("b").log and not core.get("a").log
    else:
        assert not core.get("a").log and not core.get("c").log
    assert solution["a"] in (0, 2, 4, 6, 8, 10)
    set_seed(1)
    solution.mutate()
    fresh = Solution(domain)
    for drawn in (solution, fresh):
        assert all(core.check(name, drawn[name]) for name in core.variable_list())
