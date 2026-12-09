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
# The encoding of a domain for :class:`GaussianProcessSearch`.
#
# A solution becomes two vectors: a **numeric** one in the unit cube, one coordinate per real, integer or number with a
# step (and per length of a dynamic structure), and a **categorical** one of category indices, one per categorical
# variable and one binary coordinate per element of a subset:
#
# - integers and numbers with a step are relaxed to the cube, split in as many equal cells as the grid has points, and
#   every point is brought to the center of its cell (Garrido-Merchán and Hernández-Lobato, 2020);
# - a logarithmic definition is encoded on the logarithm of its value; an integer on a logarithmic scale takes the
#   stretch of the logarithm whose values round to it, ``[log(k − ½), log(k + ½)]``, as the framework draws it;
# - a variable whose condition does not hold, and a position past the length of a dynamic structure, take a fixed value
#   (Lévesque et al., 2017): the center of the cube on a numeric coordinate, a category of its own, "absent", on a
#   categorical one;
# - a permutation is not encoded: the decoded solution takes the one of a template solution, moved by one swap.
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from metagen.framework import Domain, Solution
from metagen.framework.domain import (BaseDefinition, CategoricalDefinition, DynamicStructureDefinition,
                                      IntegerDefinition, PermutationDefinition, RealDefinition,
                                      StaticStructureDefinition, SubsetDefinition)
from metagen.framework.solution.base_solution import builtin_value
from metagen.metaheuristics.tools import solution_class

#: The value of a numeric coordinate whose variable is inactive.
NEUTRAL = 0.5


# ---------------------------------------------------------------- requirements

@dataclass(frozen=True)
class _Requirement:
    """A condition a coordinate needs to be active: a categorical or integer controller taking one of some values,
    or the length of a structure exceeding a position."""
    kind: str                      # "cat", "int" or "length"
    slot: int                      # the coordinate of the controller, in its block
    allowed: Tuple[Any, ...] = ()  # category indices ("cat") or integer values ("int")
    position: int = 0              # for "length": active when the length is greater than it
    leaf: Any = None               # the numeric leaf of an "int" or "length" controller, to decode it


# ---------------------------------------------------------------- leaves

class _NumericLeaf:
    """One numeric coordinate: a real, an integer, a number with a step or the length of a structure."""

    def __init__(self, low: float, high: float, step: Optional[float], integer: bool, log: bool) -> None:
        self.low = float(low)
        self.high = float(high)
        self.integer = integer
        self.log = log
        self.step: Optional[float] = None
        self.points = 0  # the number of grid intervals, 0 for a continuous variable
        if integer and step is None and not log:
            step = 1
        if step is not None:
            self.step = float(step)
            self.points = int(math.floor((self.high - self.low) / self.step + 1e-9))
            self.top = self.low + self.points * self.step  # the last point of the grid
        else:
            self.top = self.high
        self.slot = -1
        self.requires: List[_Requirement] = []

    @property
    def discrete(self) -> bool:
        return self.integer or self.step is not None

    def _cell(self, k: Any) -> Any:
        """The coordinate of the ``k``-th point of a linear grid: the center of the ``k``-th of ``points + 1`` equal
        cells of the cube, so that every point of the grid takes the same share of it."""
        return (k + 0.5) / (self.points + 1)

    def _log_bounds(self) -> Tuple[float, float]:
        """The ends of the cube on the logarithm: half a unit beyond the bounds of an integer, so that its first and its
        last value take the whole stretch that rounds to them."""
        # Before this margin the ends were log(low) and log(high), and each end of the range took half its stretch: on
        # an integer of [1, 4], 0.29 of the cube went to 1 instead of 0.5 (review of the gp2 branch, 9 Dec 2026).
        if self.integer:
            return math.log(self.low - 0.5), math.log(self.high + 0.5)
        return math.log(self.low), math.log(self.high)

    def encode(self, value: Any) -> float:
        if value is None:
            return NEUTRAL
        v = float(value)
        if self.log:
            low, high = self._log_bounds()
            return 0.0 if high == low else (math.log(v) - low) / (high - low)
        if self.step is not None:
            return float(self._cell(round((v - self.low) / self.step)))
        span = self.top - self.low
        return NEUTRAL if span == 0 else (v - self.low) / span

    def decode_array(self, u: np.ndarray) -> np.ndarray:
        """The values of coordinates ``u`` (any shape), on the grid when the variable is discrete."""
        u = np.clip(u, 0.0, 1.0)
        if self.log:
            low, high = self._log_bounds()
            values = np.exp(low + u * (high - low))
            if self.integer:
                values = np.clip(np.round(values), self.low, self.high)
            return values
        if self.step is not None:
            # F-83: the nearest point of the grid, with its ends at 0 and 1, gave each end half a cell.
            k = np.minimum(np.floor(u * (self.points + 1)), self.points)
            return self.low + k * self.step
        return self.low + u * (self.high - self.low)

    def snap_array(self, u: np.ndarray) -> np.ndarray:
        """Coordinates ``u`` moved to the point of the grid they fall on (unchanged for a continuous variable)."""
        if not self.discrete:
            return np.clip(u, 0.0, 1.0)
        values = self.decode_array(u)
        if self.log:
            low, high = self._log_bounds()
            return np.zeros_like(u) if high == low else (np.log(values) - low) / (high - low)
        assert self.step is not None
        return np.asarray(self._cell(np.round((values - self.low) / self.step)), dtype=float)

    def decode(self, u: float) -> Any:
        value = float(self.decode_array(np.array([u]))[0])
        if self.integer:
            return int(round(value))
        if self.step is not None:
            # On the grid up to the rounding of the product; the definition checks the same tolerance.
            k = round((value - self.low) / self.step)
            return self.low + k * self.step
        return min(max(value, self.low), self.high)

    def slots(self) -> List[Any]:
        return [self]


class _CategoricalLeaf:
    """One categorical coordinate; its code is the index of the category, and ``len(categories)`` is "absent"."""

    def __init__(self, categories: Sequence[Any]) -> None:
        self.categories = list(categories)
        self.absent = len(self.categories)
        self.slot = -1
        self.requires: List[_Requirement] = []

    def encode(self, value: Any) -> int:
        if value is None:
            return self.absent
        for index, category in enumerate(self.categories):
            if category == value and type(category) is type(value):
                return index
        for index, category in enumerate(self.categories):
            if category == value:
                return index
        raise ValueError(f"{value!r} is not one of the categories {self.categories}")

    def decode(self, code: int) -> Any:
        return self.categories[code] if 0 <= code < self.absent else self.categories[0]

    def slots(self) -> List[Any]:
        return [self]


class _SubsetNode:
    """A subset: one binary categorical coordinate per element (0 left out, 1 chosen)."""

    def __init__(self, definition: SubsetDefinition) -> None:
        _, elements, self.min_size, self.max_size = definition.get_attributes()
        self.definition = definition
        self.elements = list(elements)
        self.bits = [_CategoricalLeaf([0, 1]) for _ in self.elements]

    def encode(self, value: Any) -> List[int]:
        if value is None:
            return [bit.absent for bit in self.bits]
        chosen = {self.definition.position(member) for member in value}
        return [1 if i in chosen else 0 for i in range(len(self.elements))]

    def decode(self, codes: Sequence[int]) -> List[Any]:
        return [element for element, code in zip(self.elements, codes) if code == 1]

    def slots(self) -> List[Any]:
        return list(self.bits)


class _PermutationNode:
    """A permutation, outside the model: no coordinate."""

    def __init__(self, definition: PermutationDefinition) -> None:
        self.elements = list(definition.get_attributes()[1])

    def slots(self) -> List[Any]:
        return []


class _GroupNode:
    """A group of variables (the domain itself, or a group inside it), with the conditions among them."""

    def __init__(self, children: Dict[str, Any]) -> None:
        self.children = children

    def slots(self) -> List[Any]:
        return [slot for child in self.children.values() for slot in child.slots()]


class _StructureNode:
    """A structure: the length of a dynamic one, and one node per position it can hold."""

    def __init__(self, length: Optional[_NumericLeaf], fixed: int, positions: List[Any]) -> None:
        self.length = length
        self.fixed = fixed
        self.positions = positions

    def slots(self) -> List[Any]:
        own = [self.length] if self.length is not None else []
        return own + [slot for position in self.positions for slot in position.slots()]


# ---------------------------------------------------------------- the layout

@dataclass
class CategoricalMove:
    """A unit of the local search on the categorical block: one categorical variable, or one subset."""
    kind: str                    # "cat" or "subset"
    slots: List[int]
    categories: int = 0          # for "cat": the number of real categories
    min_size: int = 0            # for "subset"
    max_size: int = 0


@dataclass
class Layout:
    """How the solutions of a domain map to the two blocks, built once per domain."""
    domain: Domain
    root: _GroupNode
    numeric: List[_NumericLeaf] = field(default_factory=list)
    categorical: List[_CategoricalLeaf] = field(default_factory=list)
    moves: List[CategoricalMove] = field(default_factory=list)
    has_permutations: bool = False

    @property
    def d_x(self) -> int:
        return len(self.numeric)

    @property
    def d_h(self) -> int:
        return len(self.categorical)

    @property
    def cardinalities(self) -> np.ndarray:
        """The number of codes of every categorical coordinate, "absent" included."""
        return np.array([leaf.absent + 1 for leaf in self.categorical], dtype=int)

    # ---------------------------------------------------------- activity

    def active(self, xn: np.ndarray, xc: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """Which coordinates of points ``(xn, xc)`` (m, d_x) and (m, d_h) are active: boolean arrays of the same
        shapes. Every requirement is evaluated once for all the points."""
        m = xn.shape[0] if self.d_x else xc.shape[0]
        cache: Dict[_Requirement, np.ndarray] = {}

        def holds(requirement: _Requirement) -> np.ndarray:
            found = cache.get(requirement)
            if found is None:
                if requirement.kind == "cat":
                    found = np.isin(xc[:, requirement.slot], requirement.allowed)
                elif requirement.kind == "int":
                    found = np.isin(np.round(requirement.leaf.decode_array(xn[:, requirement.slot])).astype(np.int64),
                                    requirement.allowed)
                else:
                    found = requirement.leaf.decode_array(xn[:, requirement.slot]) > requirement.position + 0.5
                cache[requirement] = found
            return found

        def mask(leaves: Sequence[Any]) -> np.ndarray:
            result = np.ones((m, len(leaves)), dtype=bool)
            for j, leaf in enumerate(leaves):
                for requirement in leaf.requires:
                    result[:, j] &= holds(requirement)
            return result

        return mask(self.numeric), mask(self.categorical)

    # ---------------------------------------------------------- canonical points

    def canonical(self, xn: np.ndarray, xc: np.ndarray, rng: Optional[np.random.Generator] = None) \
            -> Tuple[np.ndarray, np.ndarray]:
        """Points made valid and comparable: numeric coordinates on their grid, inactive ones at their fixed value,
        an active categorical coordinate left "absent" drawn among its categories (with ``rng``; the first one
        without it), and every subset within its sizes. Returns new arrays."""
        xn = np.array(xn, dtype=float, copy=True)
        xc = np.array(xc, dtype=np.int64, copy=True)
        for _ in range(4):  # activating a position may activate a controller, which may activate a variable
            for leaf in self.numeric:
                xn[:, leaf.slot] = leaf.snap_array(xn[:, leaf.slot])
            active_n, active_h = self.active(xn, xc)
            xn[~active_n] = NEUTRAL
            changed = False
            for j, category in enumerate(self.categorical):
                rows = np.nonzero(active_h[:, j] & (xc[:, j] == category.absent))[0]
                if rows.size:
                    changed = True
                    xc[rows, j] = (rng.integers(0, category.absent, size=rows.size) if rng is not None else 0)
                gone = ~active_h[:, j]
                xc[gone, j] = category.absent
            if not changed:
                break
        self._repair_subsets(xc, rng)
        return xn, xc

    def _repair_subsets(self, xc: np.ndarray, rng: Optional[np.random.Generator]) -> None:
        for move in self.moves:
            if move.kind != "subset":
                continue
            bits = xc[:, move.slots]
            for row in range(bits.shape[0]):
                values = bits[row]
                if values[0] == self.categorical[move.slots[0]].absent:
                    continue  # the subset is inactive
                size = int((values == 1).sum())
                if size < move.min_size:
                    off = np.nonzero(values == 0)[0]
                    pick = rng.choice(off, move.min_size - size, replace=False) if rng is not None else off[:move.min_size - size]
                    values[pick] = 1
                elif size > move.max_size:
                    on = np.nonzero(values == 1)[0]
                    pick = rng.choice(on, size - move.max_size, replace=False) if rng is not None else on[:size - move.max_size]
                    values[pick] = 0
                xc[row, move.slots] = values

    @staticmethod
    def key(xn_row: np.ndarray, xc_row: np.ndarray) -> bytes:
        """A key that is equal for two canonical points that are the same solution of the model."""
        return np.round(xn_row, 9).tobytes() + np.asarray(xc_row, dtype=np.int64).tobytes()

    # ---------------------------------------------------------- encode and decode

    def encode(self, solution: Solution) -> Tuple[np.ndarray, np.ndarray]:
        """The canonical point of a solution."""
        xn = np.full(self.d_x, NEUTRAL)
        xc = np.array([leaf.absent for leaf in self.categorical], dtype=np.int64)
        values = {name: builtin_value(solution.get(name)) for name in self.root.children}
        self._encode_node(self.root, values, xn, xc)
        canonical_n, canonical_c = self.canonical(xn[None, :], xc[None, :])
        return canonical_n[0], canonical_c[0]

    def _encode_node(self, node: Any, value: Any, xn: np.ndarray, xc: np.ndarray) -> None:
        if isinstance(node, _NumericLeaf):
            xn[node.slot] = node.encode(value)
        elif isinstance(node, _CategoricalLeaf):
            xc[node.slot] = node.encode(value)
        elif isinstance(node, _SubsetNode):
            for bit, code in zip(node.bits, node.encode(value)):
                xc[bit.slot] = code
        elif isinstance(node, _GroupNode):
            for name, child in node.children.items():
                self._encode_node(child, None if value is None else value.get(name), xn, xc)
        elif isinstance(node, _StructureNode):
            items = [] if value is None else list(value)
            if node.length is not None:
                xn[node.length.slot] = node.length.encode(len(items) if value is not None else None)
            for i, position in enumerate(node.positions):
                self._encode_node(position, items[i] if i < len(items) else None, xn, xc)

    def decode(self, xn_row: np.ndarray, xc_row: np.ndarray, template: Optional[Solution] = None,
               rng: Optional[np.random.Generator] = None) -> Solution:
        """The solution of a canonical point. A permutation takes the value of ``template`` moved by one swap drawn
        with ``rng`` (the elements in their given order without a template)."""
        reference = ({name: builtin_value(template.get(name)) for name in self.root.children}
                     if template is not None else None)
        values = self._decode_node(self.root, xn_row, xc_row, reference, rng)
        solution = solution_class(self.domain)._empty(self.domain.get_core(), self.domain.get_connector())
        for name, value in values.items():
            solution.set(name, value)
        return solution

    def _decode_node(self, node: Any, xn: np.ndarray, xc: np.ndarray, reference: Any,
                     rng: Optional[np.random.Generator]) -> Any:
        if isinstance(node, _NumericLeaf):
            return node.decode(xn[node.slot])
        if isinstance(node, _CategoricalLeaf):
            return node.decode(int(xc[node.slot]))
        if isinstance(node, _SubsetNode):
            codes = [int(xc[bit.slot]) for bit in node.bits]
            if codes and codes[0] == node.bits[0].absent:
                return node.elements[:node.min_size]  # inactive: any valid value
            return node.decode(codes)
        if isinstance(node, _PermutationNode):
            order = list(reference) if isinstance(reference, list) and len(reference) == len(node.elements) \
                else list(node.elements)
            if rng is not None and len(order) > 1:
                i, j = rng.choice(len(order), 2, replace=False)
                order[i], order[j] = order[j], order[i]
            return order
        if isinstance(node, _GroupNode):
            return {name: self._decode_node(child, xn, xc, reference.get(name) if isinstance(reference, dict) else None,
                                             rng)
                    for name, child in node.children.items()}
        assert isinstance(node, _StructureNode)
        length = node.fixed if node.length is None else int(node.length.decode(xn[node.length.slot]))
        items = reference if isinstance(reference, list) else []
        return [self._decode_node(node.positions[i], xn, xc, items[i] if i < len(items) else None, rng)
                for i in range(length)]


# ---------------------------------------------------------------- building the layout

def build_layout(domain: Domain) -> Layout:
    """The layout of a domain."""
    layout = Layout(domain=domain, root=_GroupNode({}))
    layout.root = _build_group(domain.get_core(), layout, [])
    return layout


def _register(node: Any, layout: Layout, requires: List[_Requirement]) -> None:
    """Give the coordinates of a new node their slots and the requirements they inherit."""
    for leaf in node.slots():
        if leaf.slot >= 0:
            continue
        if isinstance(leaf, _NumericLeaf):
            leaf.slot = len(layout.numeric)
            layout.numeric.append(leaf)
        else:
            leaf.slot = len(layout.categorical)
            layout.categorical.append(leaf)
        leaf.requires = list(requires)


def _build(definition: Any, layout: Layout, requires: List[_Requirement]) -> Any:
    if isinstance(definition, IntegerDefinition):
        _, low, high, step = definition.get_attributes()
        node: Any = _NumericLeaf(low, high, step, integer=True, log=definition.log)
    elif isinstance(definition, RealDefinition):
        _, real_low, real_high, real_step = definition.get_attributes()
        node = _NumericLeaf(real_low, real_high, real_step, integer=False, log=definition.log)
    elif isinstance(definition, CategoricalDefinition):
        node = _CategoricalLeaf(definition.get_attributes()[1])
    elif isinstance(definition, SubsetDefinition):
        node = _SubsetNode(definition)
    elif isinstance(definition, PermutationDefinition):
        layout.has_permutations = True
        return _PermutationNode(definition)
    elif isinstance(definition, BaseDefinition):
        return _build_group(definition, layout, requires)
    elif isinstance(definition, (DynamicStructureDefinition, StaticStructureDefinition)):
        return _build_structure(definition, layout, requires)
    else:
        raise TypeError(f"Cannot encode a definition of type {type(definition).__name__}")
    _register(node, layout, requires)
    if isinstance(node, _CategoricalLeaf):
        layout.moves.append(CategoricalMove("cat", [node.slot], categories=len(node.categories)))
    elif isinstance(node, _SubsetNode):
        layout.moves.append(CategoricalMove("subset", [bit.slot for bit in node.bits],
                                            min_size=node.min_size, max_size=node.max_size))
    return node


def _build_group(definition: BaseDefinition, layout: Layout, requires: List[_Requirement]) -> _GroupNode:
    names = list(definition.variable_list())
    # Controllers first, so that a conditional variable can point at the coordinate of its controller.
    conditional = [name for name in names if definition.get_condition(name) is not None]
    children: Dict[str, Any] = {}
    for name in names:
        if name not in conditional:
            children[name] = _build(definition.get(name), layout, requires)
    for name in conditional:
        controller_name, values = definition.get_condition(name)  # type: ignore[misc]
        controller = children[controller_name]
        if isinstance(controller, _CategoricalLeaf):
            requirement = _Requirement("cat", controller.slot, tuple(controller.encode(v) for v in values))
        else:
            requirement = _Requirement("int", controller.slot, tuple(int(v) for v in values), leaf=controller)
        children[name] = _build(definition.get(name), layout, requires + [requirement])
    return _GroupNode({name: children[name] for name in names})


def _build_structure(definition: Any, layout: Layout, requires: List[_Requirement]) -> _StructureNode:
    length: Optional[_NumericLeaf] = None
    fixed = 0
    if isinstance(definition, DynamicStructureDefinition):
        _, low, high, step, _ = definition.get_attributes()
        length = _NumericLeaf(low, high, step, integer=True, log=False)
        _register(length, layout, requires)
    else:
        fixed = definition.get_capacity()
    positions = []
    for i in range(definition.get_capacity()):
        base = definition.get_base(i) if definition.is_positional() else definition.get_base()
        here = list(requires)
        if length is not None:
            here.append(_Requirement("length", length.slot, position=i, leaf=length))
        positions.append(_build(base, layout, here))
    return _StructureNode(length, fixed, positions)
