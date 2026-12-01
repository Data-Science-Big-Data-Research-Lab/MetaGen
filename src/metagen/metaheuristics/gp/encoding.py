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
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union, cast

import numpy as np
from scipy.stats import qmc

from metagen.framework import Domain, Solution
from metagen.framework.domain.core import (Base, BaseDefinition, CategoricalDefinition, DynamicStructureDefinition,
                                           IntegerDefinition, PermutationDefinition, RealDefinition,
                                           StaticStructureDefinition, SubsetDefinition)
from metagen.framework.solution.types import Structure

# How a domain becomes the unit cube a Gaussian process works on, and back. The normalization of
# numbers (half a step of margin on each side of a grid, logarithm on a logarithmic scale), the
# index of a category on a dimension of its own and the sampling of the cube with a scrambled
# Sobol sequence follow optuna/_gp/search_space.py of Optuna 5.1.0 (MIT License, Copyright (c)
# 2018 Preferred Networks, Inc.; its license is in __init__.py). What Optuna has no
# counterpart for is MetaGen's own: groups,
# structures, the length of a dynamic structure, conditional variables and subsets.


class _Length:
    """The key that marks, at the end of a path, the length of the dynamic structure the path reaches."""

    def __repr__(self) -> str:
        return "<length>"

    # Every instance is the same key, so that a path still finds its slot once the layout has
    # been copied or pickled, as Ray and a checkpoint do.
    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Length)

    def __hash__(self) -> int:
        return hash("<length>")


LENGTH = _Length()

Path = Tuple[Union[str, int, _Length], ...]

#: What a dimension holds when its variable is not part of the solution: a conditional variable
#: whose condition does not hold, or a position past the length of a dynamic structure. Two
#: solutions that both leave it out are at no distance on it. A category that is there always
#: differs from the neutral one; a number in the middle of its range is at no distance from it,
#: and the dimension that decides whether the variable is there tells the two apart.
NEUTRAL_NUMERIC = 0.5
NEUTRAL_CATEGORICAL = -1.0


@dataclass
class Slot:
    """One dimension of the cube: a number, a category, an element of a subset or a length."""

    path: Path
    kind: str  # "numeric", "categorical", "element" or "length"
    low: float = 0.0
    high: float = 0.0
    step: float = 0.0  # 0 for a continuous real
    log: bool = False
    integer: bool = False
    categories: List[Any] = field(default_factory=list)
    subset: Optional[Path] = None
    element: Any = None
    # What must hold for the dimension to be part of a solution: ("condition", slot of the
    # variable it depends on, the values that activate it) or ("length", slot of the length,
    # position), outer ones first.
    requires: List[Tuple[str, int, Any]] = field(default_factory=list)

    @property
    def categorical(self) -> bool:
        """Whether the slot is a category or an element of a subset."""
        return self.kind in ("categorical", "element")

    @property
    def continuous(self) -> bool:
        """Whether the slot is a number without a step, a real searched on a continuous line."""
        return self.kind == "numeric" and self.step == 0.0

    @property
    def neutral(self) -> float:
        """The coordinate the slot takes when a solution leaves it out."""
        return NEUTRAL_CATEGORICAL if self.categorical else NEUTRAL_NUMERIC

    def _scaled_bounds(self) -> Tuple[float, float]:
        low, high = self.low - 0.5 * self.step, self.high + 0.5 * self.step
        if self.log:
            low, high = math.log(low), math.log(high)
        return low, high

    def normalize(self, values: np.ndarray) -> np.ndarray:
        """Numbers of this numeric slot to the unit interval."""
        low, high = self._scaled_bounds()
        values = np.log(values) if self.log else np.asarray(values, dtype=float)
        if high == low:
            return np.full_like(values, 0.5, dtype=float)
        return (values - low) / (high - low)

    def unnormalize(self, values: np.ndarray) -> np.ndarray:
        """Points of the unit interval to numbers of this numeric slot, on its grid and inside its bounds."""
        low, high = self._scaled_bounds()
        numbers = np.asarray(values, dtype=float) * (high - low) + low
        if self.log:
            numbers = np.exp(numbers)
        if self.step:
            numbers = (numbers - self.low + 0.5 * self.step) // self.step * self.step + self.low
        return np.clip(numbers, self.low, self.high)

    # A discrete dimension is searched through its grid without building it: an integer in
    # [0, 2**31 - 1] has two thousand million values, and the grid built whole for every
    # dimension at every start of the local search took the memory and never finished.

    @property
    def size(self) -> int:
        """How many values a discrete dimension can take."""
        if self.kind == "categorical":
            return len(self.categories)
        if self.kind == "element":
            return 2
        return int(round((self.high - self.low) / self.step)) + 1

    def at(self, indices: np.ndarray) -> np.ndarray:
        """The normalized coordinates of the values of a discrete dimension at these positions of its grid."""
        indices = np.asarray(indices, dtype=float)
        if self.kind in ("categorical", "element"):
            return indices
        return self.normalize(self.low + indices * self.step)

    def nearest(self, coordinate: float) -> int:
        """The position in the grid of a discrete dimension of the value nearest to a coordinate."""
        if self.kind in ("categorical", "element"):
            return int(min(max(round(coordinate), 0), self.size - 1))
        guess = int(round((float(self.unnormalize(np.array([coordinate]))[0]) - self.low) / self.step))
        candidates = [i for i in (guess - 1, guess, guess + 1) if 0 <= i < self.size]
        return min(candidates, key=lambda i: abs(float(self.at(np.array([i]))[0]) - coordinate))

    def choices(self) -> np.ndarray:
        """The values a discrete dimension can take, normalized, in increasing order: only for a small grid."""
        return self.at(np.arange(self.size))

    def value(self, coordinate: float) -> Any:
        """What a coordinate of this slot is as a value of the domain."""
        if self.kind == "categorical":
            return self.categories[int(coordinate)]
        if self.kind == "element":
            return coordinate >= 0.5
        number = float(self.unnormalize(np.array([coordinate]))[0])
        return int(round(number)) if self.integer or self.kind == "length" else number

    def coordinate(self, value: Any) -> float:
        """What a value of the domain is as a coordinate of this slot."""
        if self.kind == "categorical":
            return float(self.categories.index(value))
        if self.kind == "element":
            return 1.0 if value else 0.0
        return float(self.normalize(np.array([float(value)]))[0])


@dataclass
class SubsetSlots:
    """
    The dimensions of a subset in a layout: the slots of its elements, one per element, in the order of the
    elements, the sizes its definition allows, and what must hold for it to be part of a solution.
    """

    path: Path
    slots: List[int]
    elements: List[Any]
    min_size: int
    max_size: int
    requires: List[Tuple[str, int, Any]]


class Layout:
    """
    The dimensions of a domain, in a fixed order: every number and category of the domain,
    groups and structures included, the length of each dynamic structure and every position
    it may hold, and one dimension per element of a subset, which is in or out. Permutations
    have none: an ordering is not a point of a cube.

    :param domain: The domain to lay out.
    :type domain: Domain
    """

    def __init__(self, domain: Domain) -> None:
        self.slots: List[Slot] = []
        self.subsets: List[SubsetSlots] = []
        self.permutations: List[Tuple[Path, List[Tuple[str, int, Any]]]] = []
        self._index: Dict[Path, int] = {}
        core = domain.get_core()
        conditions: List[Tuple[str, str, List[Any]]] = []
        for name in core.variable_list():
            condition = core.get_condition(name)
            if condition is not None:
                conditions.append((name, condition[0], list(condition[1])))
        # The variables a condition depends on are laid out first, so that a slot is always
        # resolved after the ones it requires.
        names = list(core.variable_list())
        controllers = [controller for _, controller, _ in conditions]
        ordered = [name for name in names if name in controllers] + [name for name in names if name not in controllers]
        by_name = {name: (controller, values) for name, controller, values in conditions}
        for name in ordered:
            requires: List[Tuple[str, int, Any]] = []
            if name in by_name:
                controller, values = by_name[name]
                requires = [("condition", self._index[(controller,)], values)]
            self._walk(core.get(name), (name,), requires)
        self.dimension = len(self.slots)
        self.is_categorical = np.array([slot.categorical for slot in self.slots], dtype=bool)
        self.continuous = np.flatnonzero([slot.continuous for slot in self.slots]).astype(int)
        self.discrete = np.flatnonzero([not slot.continuous for slot in self.slots]).astype(int)
        self.neutral = np.array([slot.neutral for slot in self.slots], dtype=float)
        self._requirements()

    def _requirements(self) -> None:
        """
        The distinct requirements of the layout and which dimensions need each, worked out once.

        A dimension lists the whole chain of what it needs, outer ones first: a position of a
        dynamic structure inside another lists the length of the outer one too. So a dimension
        is active when every requirement it lists holds, and a requirement on a length does not
        have to look at whether the length itself is active.
        """
        conditions: List[Tuple[int, Tuple[Any, ...]]] = []
        lengths: List[Tuple[int, int]] = []
        needs: List[Tuple[int, int]] = []  # (requirement, dimension), with lengths numbered after conditions
        for index, slot in enumerate(self.slots):
            for kind, source, value in slot.requires:
                if kind == "condition":
                    key = (source, tuple(value))
                    if key not in conditions:
                        conditions.append(key)
                    needs.append((conditions.index(key), index))
                else:
                    if (source, value) not in lengths:
                        lengths.append((source, value))
                    needs.append((-1 - lengths.index((source, value)), index))
        self._conditions = conditions
        self._length_sources = np.array([source for source, _ in lengths], dtype=int)
        self._length_positions = np.array([position for _, position in lengths], dtype=int)
        self._sources = sorted({source for source, _ in conditions} | {source for source, _ in lengths})
        #: The dimensions whose value decides which dimensions are active; moving any other one
        #: leaves the active dimensions of a point as they are.
        self.requirement_sources = frozenset(self._sources)
        # Where each length requirement reads its length among the decoded sources.
        self._length_columns = np.array([self._sources.index(source) for source, _ in lengths], dtype=int)
        # requirement x dimension, 1 where the dimension needs the requirement.
        self._needs = np.zeros((len(conditions) + len(lengths), self.dimension), dtype=np.int64)
        for requirement, index in needs:
            self._needs[requirement if requirement >= 0 else len(conditions) - 1 - requirement, index] = 1
        self._has_requirements = bool(needs)

    def _add(self, slot: Slot) -> int:
        self.slots.append(slot)
        self._index[slot.path] = len(self.slots) - 1
        return len(self.slots) - 1

    def _walk(self, definition: Base, path: Path, requires: List[Tuple[str, int, Any]]) -> None:
        if isinstance(definition, (IntegerDefinition, RealDefinition)):
            _, low, high, step = definition.get_attributes()
            integer = isinstance(definition, IntegerDefinition)
            step = float(step) if step else (1.0 if integer else 0.0)
            self._add(Slot(path, "numeric", float(low), _last_on_grid(float(low), float(high), step), step,
                           bool(definition.log), integer, requires=list(requires)))
        elif isinstance(definition, CategoricalDefinition):
            _, categories = definition.get_attributes()
            self._add(Slot(path, "categorical", categories=list(categories), requires=list(requires)))
        elif isinstance(definition, SubsetDefinition):
            _, elements, min_size, max_size = definition.get_attributes()
            slots = [self._add(Slot(path + (index,), "element", subset=path, element=element, requires=list(requires)))
                     for index, element in enumerate(elements)]
            self.subsets.append(SubsetSlots(path, slots, list(elements), int(min_size), int(max_size), list(requires)))
        elif isinstance(definition, PermutationDefinition):
            self.permutations.append((path, list(requires)))
        elif isinstance(definition, DynamicStructureDefinition):
            _, min_length, max_length, step, _ = definition.get_attributes()
            length = self._add(Slot(path + (LENGTH,), "length", float(min_length),
                                    _last_on_grid(float(min_length), float(max_length), float(step or 1)),
                                    float(step or 1), integer=True, requires=list(requires)))
            for position in range(int(max_length)):
                base = definition.get_base(position) if definition.is_positional() else definition.get_base()
                self._walk(base, path + (position,), requires + [("length", length, position)])
        elif isinstance(definition, StaticStructureDefinition):
            for position in range(definition.get_capacity()):
                base = definition.get_base(position) if definition.is_positional() else definition.get_base()
                self._walk(base, path + (position,), requires)
        elif isinstance(definition, BaseDefinition):
            for name in definition.variable_list():
                self._walk(definition.get(name), path + (name,), requires)
        else:
            raise ValueError(f"The Gaussian process cannot lay out the variable {path} of type "
                             f"{type(definition).__name__}.")

    # -- From solutions to points and back ------------------------------------------------------

    def encode(self, solution: Solution) -> np.ndarray:
        """The point of a solution; what it leaves out holds the neutral value."""
        point = self.neutral.copy()
        for index, slot in enumerate(self.slots):
            if not solution.is_active(cast(str, slot.path[0])):
                continue
            if slot.kind == "element":
                subset = _resolve(solution, cast(Path, slot.subset))
                if subset is not None:
                    point[index] = 1.0 if slot.element in subset.get() else 0.0
                continue
            if slot.kind == "length":
                structure = _resolve(solution, slot.path[:-1])
                if structure is not None:
                    point[index] = slot.coordinate(len(structure))
                continue
            leaf = _resolve(solution, slot.path)
            if leaf is not None:
                point[index] = slot.coordinate(leaf.get())
        return point

    def decode(self, point: np.ndarray, solution: Solution) -> Solution:
        """
        Set a solution to a point, in place: the lengths of its dynamic structures first, then
        every number, category and subset the point holds. A variable the point leaves out keeps
        the value the solution had. The point should be canonical (see :py:meth:`canonical`).
        """
        active = self.active(point[None, :])[0]
        for index, slot in enumerate(self.slots):
            if not active[index] or slot.kind == "element":
                continue
            if slot.kind == "length":
                structure = _resolve(solution, slot.path[:-1])
                length = slot.value(point[index])
                if structure is not None and length != len(structure):
                    structure.set(structure._new_elements(length))
                continue
            leaf = _resolve(solution, slot.path)
            if leaf is not None:
                leaf.set(slot.value(point[index]))
        for subset in self.subsets:
            if not active[subset.slots[0]]:
                continue
            leaf = _resolve(solution, subset.path)
            if leaf is not None:
                leaf.set([element for element, slot in zip(subset.elements, subset.slots) if point[slot] >= 0.5])
        return solution

    # -- Points ----------------------------------------------------------------------------------

    def active(self, points: np.ndarray) -> np.ndarray:
        """Which dimensions of each point are part of the solution it stands for."""
        if not self._has_requirements:
            return np.ones(points.shape, dtype=bool)
        # Each dimension a requirement reads is decoded once for every point, with NumPy: decoding
        # it point by point, once per dimension that depends on it, was nearly all the time of an
        # iteration on a domain with long dynamic structures (53 s on the full domain of the tests).
        # Then each distinct requirement is checked once, and a dimension is active when none of
        # those it needs fails: walking the dimensions in Python at every call was 72 % of a run on
        # that domain, about 80 000 calls in 6 iterations (F-86).
        decoded = {source: self._decoded(source, points[:, source]) for source in self._sources}
        holds = np.empty((len(points), len(self._needs)), dtype=bool)
        for row, (source, values) in enumerate(self._conditions):
            holds[:, row] = self._satisfies(source, decoded[source], list(values))
        if len(self._length_sources):
            sources = np.stack([decoded[source] for source in self._sources], axis=1)
            holds[:, len(self._conditions):] = sources[:, self._length_columns] > self._length_positions
        return ((~holds).astype(np.int64) @ self._needs) == 0

    def _decoded(self, index: int, coordinates: np.ndarray) -> np.ndarray:
        """The coordinates of a dimension as values: a category by its index, a number on its grid."""
        slot = self.slots[index]
        if slot.kind == "categorical":
            return coordinates.astype(int)
        if slot.kind == "element":
            return coordinates >= 0.5
        numbers = slot.unnormalize(coordinates)
        return np.rint(numbers).astype(int) if slot.integer or slot.kind == "length" else numbers

    def _satisfies(self, index: int, decoded: np.ndarray, values: List[Any]) -> np.ndarray:
        """Whether the decoded values of a dimension are among the values a condition gives."""
        slot = self.slots[index]
        if slot.kind == "categorical":
            allowed = [position for position, category in enumerate(slot.categories) if category in values]
            return np.isin(decoded, allowed)
        return np.isin(decoded, values)

    def canonical(self, points: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        The points with every dimension they leave out set to its neutral value, and which
        dimensions those are.
        """
        if not self._has_requirements:
            return points, np.ones(points.shape, dtype=bool)
        active = self.active(points)
        return np.where(active, points, self.neutral), active

    def valid(self, points: np.ndarray) -> np.ndarray:
        """Whether every subset a point holds has a size its definition allows."""
        valid = np.ones(len(points), dtype=bool)
        for subset in self.subsets:
            sizes = (points[:, subset.slots] >= 0.5).sum(axis=1)
            used = points[:, subset.slots[0]] != NEUTRAL_CATEGORICAL
            valid &= ~used | ((sizes >= subset.min_size) & (sizes <= subset.max_size))
        return valid

    def sample(self, n: int, rng: np.random.Generator) -> np.ndarray:
        """
        ``n`` canonical points drawn with a scrambled Sobol sequence: numbers on their grid,
        categories by their index, and subsets of an allowed size, the size first.
        """
        if self.dimension == 0:
            return np.empty((n, 0))
        engine = qmc.Sobol(self.dimension, scramble=True, seed=int(rng.integers(np.iinfo(np.int32).max)))
        with warnings.catch_warnings():
            # A count that is not a power of two only loses the balance of the sequence.
            warnings.simplefilter("ignore", UserWarning)
            points = engine.random(n)
        for index, slot in enumerate(self.slots):
            if slot.kind == "categorical":
                points[:, index] = np.floor(points[:, index] * len(slot.categories))
            elif not slot.continuous and slot.kind != "element":
                points[:, index] = slot.normalize(slot.unnormalize(points[:, index]))
        for subset in self.subsets:
            sizes = rng.integers(subset.min_size, subset.max_size + 1, size=n)
            chosen = np.zeros((n, len(subset.slots)))
            for row, size in enumerate(sizes):
                chosen[row, rng.choice(len(subset.slots), size=int(size), replace=False)] = 1.0
            points[:, subset.slots] = chosen
        return self.canonical(points)[0]


def _last_on_grid(low: float, high: float, step: float) -> float:
    """The greatest value of a grid that starts at ``low`` and moves by ``step`` without passing ``high``."""
    # Optuna's distributions bring the upper bound down to the grid. Without it the cube reached
    # up to ``high``, which a step that does not divide the range leaves off the grid: an integer
    # in [1, 6] with step 2 was proposed as 6 and the domain refused it, on every seed.
    if not step:
        return high
    return low + math.floor((high - low) / step + 1e-9) * step


def _resolve(solution: Solution, path: Path) -> Any:
    """What a path reaches in a solution: a variable, a structure, a group; None past a structure's end."""
    current: Any = solution
    for key in path:
        if isinstance(current, Solution):
            current = current.get_variables()[cast(str, key)]
        elif isinstance(current, Structure):
            if cast(int, key) >= len(current):
                return None
            current = current.get(key)
        else:
            return None
    return current
