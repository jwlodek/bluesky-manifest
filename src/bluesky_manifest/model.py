"""Pydantic models of the plan catalog and device registry documents.

:class:`PlanCatalog`, :class:`DeviceRegistry`, :class:`RegistryDelta` and
:class:`PlanCall` are the four documents of ``docs/plan_device_schema.md``.
Loading a document validates it; the published JSON Schema is generated from
these models (see :mod:`bluesky_manifest.schema`). They need no devices or
control-system packages, so a remote client can use them on documents it
receives; :meth:`PlanCatalog.from_namespace` and
:meth:`DeviceRegistry.from_namespace` build them from a local namespace.
"""

from __future__ import annotations

import numbers
import re
from collections.abc import Iterator, Mapping, Sequence, Sized
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from event_model.documents import event_descriptor as event_model
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    WithJsonSchema,
    model_validator,
    with_config,
)

SCHEMA_VERSION = 1

_TOP = re.compile(r"[A-Za-z_]\w*")
_STEP = re.compile(r"\.([A-Za-z_]\w*)|\[(\d+)\]|\['(\w+)'\]")


class _NoDefault:
    def __repr__(self) -> str:
        return "NO_DEFAULT"


#: The default of a parameter or field that has none.
NO_DEFAULT: Any = _NoDefault()

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
QualifiedName = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"),
]
#: Name of a bluesky protocol, e.g. ``Readable`` or ``Movable``.
Protocol = Annotated[str, StringConstraints(min_length=1)]
Revision = Annotated[int, Field(ge=0)]
#: A JSON number; integers stay integers, as written.
Number = Annotated[int | float, WithJsonSchema({"type": "number"})]

#: A parameter or field value in a document: JSON, with devices, plans and
#: records as tagged objects (``{"$device": path}``, ``{"$plan": name}``,
#: ``{"$record": name, <field>: <value>, ...}``).
Value = Annotated[JsonValue, WithJsonSchema({"allOf": [{"$ref": "#/$defs/Value"}]})]

# NO_DEFAULT is never serialized: a parameter or field without one leaves it out.
_DEFAULT: Any = Field(
    default_factory=lambda: NO_DEFAULT, exclude_if=lambda v: v is NO_DEFAULT
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @classmethod
    def from_dict(cls, document: Mapping[str, Any]):
        """Return the model of ``document``, validating it."""
        return cls.model_validate(document)

    def to_dict(self) -> dict[str, Any]:
        """Return the document, with only the keys that were given."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)


class UiHints(BaseModel):
    """Presentation hints; clients may ignore any of them."""

    model_config = ConfigDict(extra="allow", frozen=True, strict=True)

    label: str | None = None
    group: str | None = None
    order: int | None = None
    widget: str | None = Field(
        None, description="Preferred editor, e.g. 'slider', 'spinbox', 'file'."
    )
    hidden: bool = False
    advanced: bool = False


# -- Type expressions ---------------------------------------------------------


class NumberType(_Model):
    """A float, as ``float``."""

    kind: Literal["number"]
    units: str | None = None
    minimum: Number | None = None
    maximum: Number | None = None
    exclusive_minimum: Number | None = None
    exclusive_maximum: Number | None = None
    step: Annotated[Number, Field(gt=0)] | None = Field(
        None, description="Increment for editors; not enforced."
    )
    precision: Annotated[int, Field(ge=0)] | None = None


class IntegerType(_Model):
    """An integer, as ``int``."""

    kind: Literal["integer"]
    units: str | None = None
    minimum: int | None = None
    maximum: int | None = None
    step: Annotated[int, Field(ge=1)] | None = None


class BooleanType(_Model):
    """A boolean, as ``bool``."""

    kind: Literal["boolean"]


class StringType(_Model):
    """A string, as ``str``."""

    kind: Literal["string"]
    min_length: Annotated[int, Field(ge=0)] | None = None
    max_length: Annotated[int, Field(ge=0)] | None = None
    pattern: str | None = Field(
        None, description="Regular expression the value must match."
    )


class LiteralType(_Model):
    """One of a few fixed values, as ``typing.Literal``."""

    kind: Literal["literal"]
    values: Annotated[list[str | int | float | bool | None], Field(min_length=1)]


class EnumChoice(_Model):
    """A member of an :class:`EnumType`."""

    value: str | int | float | bool = Field(description="What is passed to the plan.")
    label: str | None = Field(None, description="Shown to the user; else the value.")
    description: str | None = None


class EnumType(_Model):
    """An ``Enum`` subclass; the plan is passed a choice's value."""

    kind: Literal["enum"]
    name: QualifiedName
    choices: Annotated[list[EnumChoice], Field(min_length=1)]


class DeviceType(_Model):
    """A device with every listed protocol and, if any, one of the listed classes."""

    kind: Literal["device"]
    protocols: list[Protocol] = []
    classes: list[QualifiedName] = []
    signals: bool = Field(False, description="True to also accept bare signals.")
    exclude_classes: list[QualifiedName] = Field(
        [], description="Devices that are instances of any of these don't fit."
    )
    exclude_protocols: list[Protocol] = Field(
        [], description="Devices satisfying any of these don't fit."
    )
    exclude_devices: list[str] = Field(
        [], description="Registry paths of devices that don't fit."
    )
    include_classes: list[QualifiedName] = Field(
        [], description="Excluded devices that are instances of these fit anyway."
    )
    include_protocols: list[Protocol] = Field(
        [], description="Excluded devices satisfying any of these fit anyway."
    )
    include_devices: list[str] = Field(
        [], description="Registry paths of excluded devices that fit anyway."
    )
    only_devices: list[str] = Field(
        [], description="If given, only devices at these registry paths fit."
    )
    arguments: dict[QualifiedName, list[TypeExpr]] = Field(
        {},
        description="Type arguments the device must have, by generic, e.g. "
        "Movable: [number], or a type_variable to share with other parameters.",
    )


class PlanType(_Model):
    """A plan from the catalog, passed by name."""

    kind: Literal["plan"]
    names: list[str] | None = Field(
        None, description="Allowed plan names; all plans if omitted."
    )


class SequenceType(_Model):
    """A list, as ``list[T]`` or ``Sequence[T]``; ``unique`` for sets."""

    kind: Literal["sequence"]
    items: TypeExpr
    min_items: Annotated[int, Field(ge=0)] | None = None
    max_items: Annotated[int, Field(ge=0)] | None = None
    unique: bool = False


class ArrayType(_Model):
    """An n-dimensional array, as ``numpy.ndarray``, of ``items`` elements.

    Passed as nested lists, ``dimensions`` deep. ``shape`` gives each
    dimension's size, or null where it may be any size; without it, any.
    """

    kind: Literal["array"]
    items: TypeExpr = Field(description="The type of each element.")
    dimensions: Annotated[int, Field(ge=1)]
    shape: list[Annotated[int, Field(ge=0)] | None] | None = Field(
        None, description="Each dimension's size, or null if it isn't fixed."
    )

    @model_validator(mode="after")
    def _shape_matches_dimensions(self) -> ArrayType:
        if self.shape is not None and len(self.shape) != self.dimensions:
            raise ValueError(f"shape must have {self.dimensions} sizes")
        return self

    def size(self, dimension: int) -> int | None:
        """Return the fixed size of ``dimension``, or None if it may be any."""
        return None if self.shape is None else self.shape[dimension]


class TupleType(_Model):
    """Fixed length, positionally typed, as ``tuple[int, float]``."""

    kind: Literal["tuple"]
    items: list[TypeExpr]


class MappingType(_Model):
    """String keys to values, as ``dict[str, T]``."""

    kind: Literal["mapping"]
    values: TypeExpr
    min_items: Annotated[int, Field(ge=0)] | None = None
    max_items: Annotated[int, Field(ge=0)] | None = None


class UnionType(_Model):
    """Any one of the options, as ``A | B``."""

    kind: Literal["union"]
    options: Annotated[list[TypeExpr], Field(min_length=2)]


class OptionalType(_Model):
    """The type, or null."""

    kind: Literal["optional"]
    of: TypeExpr


class RecordField(_Model):
    """A record field: like a parameter, but always passed by keyword."""

    name: Identifier
    type: TypeExpr
    required: bool
    default: Value = _DEFAULT
    description: str | None = None
    ui: UiHints | None = None

    @property
    def has_default(self) -> bool:
        """Whether the catalog gives a default; ``None`` is a valid default."""
        return "default" in self.model_fields_set


class RecordType(_Model):
    """A dataclass (or similar), built from keyword arguments."""

    kind: Literal["record"]
    name: QualifiedName
    description: str | None = None
    fields: list[RecordField]
    inline: bool = Field(
        False, description="Show the fields on one line in forms, not a sub-form."
    )


class CyclerItem(_Model):
    """A position in a :class:`CyclerType`'s groups, e.g. a scan's ``start``.

    Like a record field, but positional and always given, so unnamed: forms
    label it with ``ui.label``, else its type.
    """

    type: TypeExpr
    description: str | None = None
    ui: UiHints | None = None


class CyclerType(_Model):
    """The ``*args`` of a plan, in repeating groups of these items.

    E.g. ``motor1, start1, stop1, motor2, start2, stop2`` for a ``scan``. Only
    the type of a ``var_positional`` parameter.
    """

    kind: Literal["cycler"]
    items: Annotated[list[CyclerItem], Field(min_length=1)]
    min_groups: Annotated[int, Field(ge=0)] = 1
    max_groups: Annotated[int, Field(ge=0)] | None = None

    @property
    def types(self) -> list[TypeExpr]:
        """Each item's type, in group order."""
        return [item.type for item in self.items]


class TypeVariableType(_Model):
    """A use of one of the plan's ``type_variables``, by name.

    Every use of a name stands for the same type in a call: e.g. ``value: T``
    with ``motor: Movable[T]`` is whatever that motor's ``set()`` takes. In a
    ``per_group`` variable's cycler, each group has its own.
    """

    kind: Literal["type_variable"]
    name: Identifier


class TypeVariable(_Model):
    """A plan's type variable: what its uses may be, and how they're shared."""

    options: Annotated[list[TypeExpr], Field(min_length=2)] | None = Field(
        None, description="It is one of these (a TypeVar's constraints)."
    )
    bound: TypeExpr | None = Field(
        None, description="It fits this (a TypeVar's bound)."
    )
    per_group: bool = Field(
        False, description="Only in a cycler's items, and solved per group."
    )

    @model_validator(mode="after")
    def _options_or_bound(self) -> TypeVariable:
        if self.options is not None and self.bound is not None:
            raise ValueError("give options or a bound, not both")
        return self


class AnyType(_Model):
    """Anything; a form can't build it."""

    kind: Literal["any"]
    python: str | None = Field(None, description="The Python annotation, to show.")


#: The type expression models, as named in the JSON Schema.
TYPE_MODELS: tuple[type[_Model], ...] = (
    NumberType,
    IntegerType,
    BooleanType,
    StringType,
    LiteralType,
    EnumType,
    DeviceType,
    PlanType,
    SequenceType,
    ArrayType,
    TupleType,
    MappingType,
    UnionType,
    OptionalType,
    RecordType,
    CyclerType,
    TypeVariableType,
    AnyType,
)

#: A parameter, field or setpoint type, as a tree; ``kind`` says which.
TypeExpr = Annotated[
    NumberType
    | IntegerType
    | BooleanType
    | StringType
    | LiteralType
    | EnumType
    | DeviceType
    | PlanType
    | SequenceType
    | ArrayType
    | TupleType
    | MappingType
    | UnionType
    | OptionalType
    | RecordType
    | CyclerType
    | TypeVariableType
    | AnyType,
    Field(discriminator="kind"),
    # Defined in bluesky_manifest.schema; allOf stops pydantic resolving the $ref.
    WithJsonSchema({"allOf": [{"$ref": "#/$defs/TypeExpr"}]}),
]


def as_type(expr: TypeExpr | Mapping[str, Any]) -> TypeExpr:
    """Return ``expr`` as a type expression model; it may be a document dict."""
    if isinstance(expr, BaseModel):
        return expr
    return _TYPE_EXPR.validate_python(expr)


def children(expr: TypeExpr) -> list[TypeExpr]:
    """Return the type expressions directly inside ``expr``."""
    if isinstance(expr, DeviceType):
        return [a for args in expr.arguments.values() for a in args]
    if isinstance(expr, SequenceType | ArrayType):
        return [expr.items]
    if isinstance(expr, TupleType):
        return list(expr.items)
    if isinstance(expr, CyclerType):
        return expr.types
    if isinstance(expr, MappingType):
        return [expr.values]
    if isinstance(expr, UnionType):
        return list(expr.options)
    if isinstance(expr, OptionalType):
        return [expr.of]
    if isinstance(expr, RecordType):
        return [f.type for f in expr.fields]
    return []


def walk_types(
    expr: TypeExpr | Mapping[str, Any], cycler: CyclerType | None = None
) -> Iterator[tuple[TypeExpr, CyclerType | None]]:
    """Yield every type in ``expr`` (itself first), with the cycler it is in."""
    expr = as_type(expr)
    yield expr, cycler
    inner = expr if isinstance(expr, CyclerType) else cycler
    for child in children(expr):
        yield from walk_types(child, inner)


def device_types(expr: TypeExpr | Mapping[str, Any]) -> list[DeviceType]:
    """Return every ``device`` type in ``expr``, at any depth (including records)."""
    return [t for t, _ in walk_types(expr) if isinstance(t, DeviceType)]


def type_mismatch(
    expr: TypeExpr | Mapping[str, Any] | None,
    value: Any,
    variables: Mapping[str, TypeVariable] | None = None,
) -> str | None:
    """Return why ``value`` doesn't fit type ``expr``, or None if it does.

    Checks kinds, enum choices and literal values, and the bounds and lengths
    of constrained types, on Python values: enum members are compared by value,
    and a record may be a dataclass instance or a mapping. Devices aren't
    checked, as a value names a device only in a plan call, and with no
    ``expr`` (an unknown type) any value fits. To check a ``PlanCall``'s JSON
    arguments, use :func:`~bluesky_manifest.validate_call` instead.
    """
    if expr is None:
        return None
    expr = as_type(expr)
    if isinstance(value, Enum):
        value = value.value
    if isinstance(expr, AnyType | DeviceType | PlanType):
        return None
    if isinstance(expr, TypeVariableType):
        # Its type is only known in a call; check its declaration if given.
        declared = (variables or {}).get(expr.name)
        if declared is None:
            return None
        if declared.options:
            reasons = [type_mismatch(o, value) for o in declared.options]
            return None if None in reasons else f"{value!r} fits none of its types"
        return type_mismatch(declared.bound, value)
    if isinstance(expr, OptionalType):
        return None if value is None else type_mismatch(expr.of, value)
    if isinstance(expr, UnionType):
        if any(type_mismatch(option, value) is None for option in expr.options):
            return None
        return f"{value!r} fits none of its types"
    if isinstance(expr, LiteralType):
        if value in expr.values:
            return None
        return f"{value!r} is not one of {expr.values}"
    if isinstance(expr, EnumType):
        choices = [choice.value for choice in expr.choices]
        return None if value in choices else f"{value!r} is not one of {choices}"
    if isinstance(expr, BooleanType):
        return None if isinstance(value, bool) else f"{value!r} is not a boolean"
    if isinstance(expr, IntegerType | NumberType):
        return _number_mismatch(expr, value)
    if isinstance(expr, StringType):
        if not isinstance(value, str):
            return f"{value!r} is not a string"
        return _length_mismatch(value, expr.min_length, expr.max_length)
    if isinstance(expr, SequenceType | TupleType):
        return _items_mismatch(expr, value)
    if isinstance(expr, ArrayType):
        return _array_mismatch(expr, value)
    if isinstance(expr, CyclerType):
        return _cycler_mismatch(expr, value)
    if isinstance(expr, MappingType):
        if not isinstance(value, Mapping):
            return f"{value!r} is not a mapping"
        if (
            reason := _length_mismatch(value, expr.min_items, expr.max_items)
        ) is not None:
            return reason
        for item in value.values():
            if (reason := type_mismatch(expr.values, item)) is not None:
                return reason
        return None
    return _record_mismatch(expr, value)


def type_fits(
    source: TypeExpr | Mapping[str, Any], target: TypeExpr | Mapping[str, Any]
) -> bool:
    """Return True if every value of type ``source`` is a value of ``target``.

    By kind and structure: bounds and lengths aren't compared, and an
    ``integer`` fits a ``number``. A type variable fits, and is fitted by,
    anything, as its type isn't known here.
    """
    source, target = as_type(source), as_type(target)
    if (
        isinstance(target, AnyType)
        or isinstance(source, TypeVariableType)
        or isinstance(target, TypeVariableType)
    ):
        return True
    if isinstance(target, OptionalType):
        if isinstance(source, OptionalType):
            return type_fits(source.of, target.of)
        if isinstance(source, LiteralType) and source.values == [None]:
            return True
        return type_fits(source, target.of)
    if isinstance(source, UnionType):
        return all(type_fits(o, target) for o in source.options)
    if isinstance(target, UnionType):
        return any(type_fits(source, o) for o in target.options)
    if isinstance(source, LiteralType):
        return all(type_mismatch(target, v) is None for v in source.values)
    if isinstance(source, IntegerType) and isinstance(target, NumberType):
        return True
    if type(source) is not type(target):
        return False
    if isinstance(source, EnumType) and isinstance(target, EnumType):
        mine, theirs = (
            {c.value for c in source.choices},
            {c.value for c in target.choices},
        )
        return source.name == target.name or mine <= theirs
    if isinstance(source, RecordType) and isinstance(target, RecordType):
        return source.name == target.name
    if isinstance(source, ArrayType) and isinstance(target, ArrayType):
        return (
            source.dimensions == target.dimensions
            and all(
                target.size(d) in (None, source.size(d))
                for d in range(target.dimensions)
            )
            and type_fits(source.items, target.items)
        )
    if isinstance(source, SequenceType | MappingType | TupleType):
        mine, theirs = children(source), children(target)
        return len(mine) == len(theirs) and all(
            type_fits(a, b) for a, b in zip(mine, theirs, strict=True)
        )
    return True


def same_type(a: TypeExpr | Mapping[str, Any], b: TypeExpr | Mapping[str, Any]) -> bool:
    """Return True if ``a`` and ``b`` fit each other (see :func:`type_fits`)."""
    return type_fits(a, b) and type_fits(b, a)


def _number_mismatch(expr: IntegerType | NumberType, value: Any) -> str | None:
    integer = isinstance(expr, IntegerType)
    wanted = numbers.Integral if integer else numbers.Real
    if isinstance(value, bool) or not isinstance(value, wanted):
        return f"{value!r} is not {'an integer' if integer else 'a number'}"
    exclusive_minimum = getattr(expr, "exclusive_minimum", None)
    exclusive_maximum = getattr(expr, "exclusive_maximum", None)
    bounds = (
        (expr.minimum, lambda v, b: v >= b, ">="),
        (expr.maximum, lambda v, b: v <= b, "<="),
        (exclusive_minimum, lambda v, b: v > b, ">"),
        (exclusive_maximum, lambda v, b: v < b, "<"),
    )
    for bound, holds, symbol in bounds:
        if bound is not None and not holds(value, bound):
            return f"{value!r} is not {symbol} {bound}"
    if integer and expr.step and value % expr.step:
        return f"{value!r} is not a multiple of {expr.step}"
    return None


def _length_mismatch(
    value: Sized, minimum: int | None, maximum: int | None
) -> str | None:
    if minimum is not None and len(value) < minimum:
        return f"{value!r} is shorter than {minimum}"
    if maximum is not None and len(value) > maximum:
        return f"{value!r} is longer than {maximum}"
    return None


def _items_mismatch(expr: SequenceType | TupleType, value: Any) -> str | None:
    if isinstance(value, str | bytes) or not isinstance(value, Sequence):
        return f"{value!r} is not a sequence"
    if isinstance(expr, TupleType):
        if len(value) != len(expr.items):
            return f"{value!r} does not have {len(expr.items)} items"
        pairs = zip(expr.items, value, strict=True)
    else:
        if (
            reason := _length_mismatch(value, expr.min_items, expr.max_items)
        ) is not None:
            return reason
        pairs = ((expr.items, item) for item in value)
    for item_expr, item in pairs:
        if (reason := type_mismatch(item_expr, item)) is not None:
            return reason
    return None


def _array_mismatch(expr: ArrayType, value: Any) -> str | None:
    # A numpy array is checked as the nested lists it is passed as.
    if callable(getattr(value, "tolist", None)) and hasattr(value, "ndim"):
        if value.ndim != expr.dimensions:
            return f"it has {value.ndim} dimensions, not {expr.dimensions}"
        value = value.tolist()
    return _nested_mismatch(expr, value, 0)


def _nested_mismatch(expr: ArrayType, value: Any, dimension: int) -> str | None:
    if dimension == expr.dimensions:
        return type_mismatch(expr.items, value)
    if isinstance(value, str | bytes) or not isinstance(value, Sequence):
        return f"{_short(value)} is not {expr.dimensions - dimension}-dimensional"
    size = expr.size(dimension)
    if size is not None and len(value) != size:
        return f"dimension {dimension} has {len(value)} items, not {size}"
    for item in value:
        if (reason := _nested_mismatch(expr, item, dimension + 1)) is not None:
            return reason
    return None


def _short(value: Any, limit: int = 40) -> str:
    text = repr(value)
    return text if len(text) <= limit else f"{text[: limit - 5]}...{text[-1]}"


def _cycler_mismatch(expr: CyclerType, value: Any) -> str | None:
    if isinstance(value, str | bytes) or not isinstance(value, Sequence):
        return f"{value!r} is not a sequence"
    size = len(expr.items)
    if len(value) % size:
        return f"{len(value)} arguments don't make groups of {size}"
    groups = len(value) // size
    if groups < expr.min_groups:
        return f"{groups} groups is fewer than {expr.min_groups}"
    if expr.max_groups is not None and groups > expr.max_groups:
        return f"{groups} groups is more than {expr.max_groups}"
    for i, item in enumerate(value):
        if (reason := type_mismatch(expr.items[i % size].type, item)) is not None:
            return reason
    return None


def _record_mismatch(expr: RecordType, value: Any) -> str | None:
    for f in expr.fields:
        if isinstance(value, Mapping):
            present, item = f.name in value, value.get(f.name)
        else:
            present, item = hasattr(value, f.name), getattr(value, f.name, None)
        if not present:
            if f.required:
                return f"{value!r} has no {f.name!r}"
            continue
        if (reason := type_mismatch(f.type, item)) is not None:
            return reason
    return None


def variable_admits(declared: TypeVariable, expr: TypeExpr) -> bool:
    """Return True if type variable ``declared`` may be the type ``expr``."""
    if declared.options:
        return any(type_fits(expr, o) for o in declared.options)
    return declared.bound is None or type_fits(expr, declared.bound)


# -- Plans --------------------------------------------------------------------

_POSITIONAL = ("positional_only", "positional_or_keyword")


class Parameter(_Model):
    """A plan parameter."""

    name: Identifier
    kind: Literal[
        "positional_only",
        "positional_or_keyword",
        "var_positional",
        "keyword_only",
        "var_keyword",
    ]
    type: TypeExpr
    required: bool
    default: Value = _DEFAULT
    description: str | None = None
    ui: UiHints | None = None

    @property
    def has_default(self) -> bool:
        """Whether the catalog gives a default; ``None`` is a valid default."""
        return "default" in self.model_fields_set

    @model_validator(mode="after")
    def _cycler_only_for_args(self) -> Parameter:
        if isinstance(self.type, CyclerType) and self.kind != "var_positional":
            raise ValueError("a cycler type is only for a var_positional parameter")
        return self


class PlanDescription(_Model):
    """A plan in a :class:`PlanCatalog`."""

    name: str
    module: QualifiedName | None = None
    description: str | None = None
    parameters: list[Parameter]
    gui_supported: bool = Field(
        True, description="False if a required parameter can't be entered in a form."
    )
    type_variables: dict[Identifier, TypeVariable] = Field(
        {}, description="Types shared between parameters, by name."
    )
    ui: UiHints | None = None

    @model_validator(mode="after")
    def _type_variables_are_declared(self) -> PlanDescription:
        used: dict[str, bool] = {}  # name -> only in cyclers
        for p in self.parameters:
            for expr, cycler in walk_types(p.type):
                if isinstance(expr, TypeVariableType):
                    used[expr.name] = used.get(expr.name, True) and cycler is not None
        if missing := sorted(set(used) - set(self.type_variables)):
            raise ValueError(f"undeclared type variables: {missing}")
        if unused := sorted(set(self.type_variables) - set(used)):
            raise ValueError(f"unused type variables: {unused}")
        for name, declared in self.type_variables.items():
            if declared.per_group and not used[name]:
                raise ValueError(f"{name} is per_group but used outside a cycler")
        return self

    def parameter(self, name: str) -> Parameter:
        """Return the parameter called ``name``.

        Raises
        ------
        KeyError
            If there is no such parameter.
        """
        for p in self.parameters:
            if p.name == name:
                return p
        raise KeyError(name)

    def device_parameters(self) -> list[Parameter]:
        """Return the parameters that take a device anywhere in their type."""
        return [p for p in self.parameters if device_types(p.type)]

    def bind(self, args: Sequence[Any], kwargs: Mapping[str, Any]) -> dict[str, Any]:
        """Return the arguments of a call by parameter name, as keywords.

        Raises
        ------
        TypeError
            If there are more positional arguments than positional parameters.
        """
        positional = [p.name for p in self.parameters if p.kind in _POSITIONAL]
        if len(args) > len(positional):
            raise TypeError(
                f"{self.name} takes {len(positional)} positional arguments by name, "
                f"not {len(args)}"
            )
        return {**dict(zip(positional, args, strict=False)), **kwargs}

    def matches(self, text: str) -> bool:
        """Return True if ``text`` is in the name, description or a parameter name.

        Case is ignored.
        """
        needle = text.lower()
        haystacks = [
            self.name,
            self.description or "",
            *(p.name for p in self.parameters),
        ]
        return any(needle in h.lower() for h in haystacks)

    def call_model(self, registry: DeviceRegistry | None = None) -> type[BaseModel]:
        """Return a pydantic model of this plan's arguments, by name.

        See :func:`~bluesky_manifest.validate.call_model`.
        """
        from bluesky_manifest.validate import call_model

        return call_model(self, registry)


class _Document(_Model):
    schema_version: Literal[1] = SCHEMA_VERSION

    def model_post_init(self, context: Any, /) -> None:
        # Always write schema_version, even when it was left to its default.
        self.__pydantic_fields_set__.add("schema_version")


class PlanCatalog(_Document):
    """The plans that may be run, by name."""

    revision: Revision = 0
    plans: dict[str, PlanDescription] = Field(
        default_factory=dict, description="Plan name to plan."
    )

    def __getitem__(self, name: str) -> PlanDescription:
        """Return the plan called ``name``."""
        return self.plans[name]

    def __iter__(self) -> Iterator[str]:  # type: ignore[override]
        """Iterate over the plan names."""
        return iter(self.plans)

    def __len__(self) -> int:
        """Return the number of plans."""
        return len(self.plans)

    def __contains__(self, name: object) -> bool:
        """Return True if there is a plan called ``name``."""
        return name in self.plans

    def search(self, text: str) -> list[PlanDescription]:
        """Return the plans with ``text`` in their name, description or parameters."""
        return [p for p in self.plans.values() if p.matches(text)]

    def gui_plans(self) -> list[PlanDescription]:
        """Return the plans a form can build every required parameter of."""
        return [p for p in self.plans.values() if p.gui_supported]

    def plans_taking(
        self, path: str, registry: DeviceRegistry
    ) -> list[tuple[PlanDescription, Parameter]]:
        """Return ``(plan, parameter)`` for each parameter the device at ``path`` fits.

        Raises
        ------
        KeyError
            If ``path`` is not in ``registry``.
        """
        registry.node(path)
        return [
            (plan, p)
            for plan in self.plans.values()
            for p in plan.parameters
            if any(registry.satisfies(path, t) for t in device_types(p.type))
        ]

    @classmethod
    def from_namespace(
        cls, namespace: Mapping[str, Any], revision: int = 0
    ) -> PlanCatalog:
        """Describe the plans in ``namespace``.

        See :func:`~bluesky_manifest.plan_catalog`.
        """
        from bluesky_manifest.generate import plan_catalog

        return cls.model_validate(plan_catalog(namespace, revision))


class PlanCall(_Model):
    """A request to run a plan from the catalog."""

    plan: str
    args: list[Value] = []
    kwargs: dict[Identifier, Value] = {}


# -- Devices ------------------------------------------------------------------


@with_config(ConfigDict(extra="allow"))
class DataKey(event_model.DataKey):
    """The node's own event-model ``DataKey``, as ``describe()`` returns it.

    event-model's definition, but keeping any extra keys a device adds, as
    event-model's own JSON Schema allows. (pydantic applies this to the nested
    ``limits`` too, which event-model's schema keeps closed.)
    """


class DeviceNode(_Model):
    """A device or signal in a :class:`DeviceRegistry`."""

    classes: Annotated[list[QualifiedName], Field(min_length=1)] = Field(
        description="Public device classes in the MRO, most derived first."
    )
    protocols: list[Protocol]
    signal: bool = Field(False, description="True for a signal rather than a device.")
    name: str | None = Field(None, description="Its own name, its data key prefix.")
    description: str | None = None
    connected: bool | None = None
    mock: bool = Field(
        False, description="True for an ophyd-async device connected in mock mode."
    )
    baseline: bool = Field(
        False, description="True if read in the baseline of the SupplementalData."
    )
    access: Literal["r", "rw", "w", "x"] | None = Field(None, description="Signals.")
    read_format: Literal["hinted", "read", "config", "none"] | None = Field(
        None, description="How its parent reads it."
    )
    hinted_fields: list[str] = []
    type_arguments: dict[QualifiedName, list[TypeExpr]] = Field(
        {},
        description="Generic to its type arguments, for the generics it is, "
        "e.g. bluesky.protocols.Movable: [number] for what set() accepts.",
    )
    datakey: DataKey | None = None
    index: Literal["int", "str"] | None = Field(
        None,
        description="DeviceVector ('int') and DeviceMap ('str') nodes: children "
        "are addressed as [1] or ['x'].",
    )
    children: dict[str, DeviceNode] = {}
    ui: UiHints | None = None

    def satisfies(
        self,
        expr: TypeExpr | Mapping[str, Any],
        path: str | None = None,
        variables: Mapping[str, TypeVariable] | None = None,
        bindings: Mapping[str, TypeExpr] | None = None,
    ) -> bool:
        """Return True if this node can be passed as a ``device`` type ``expr``.

        It must have every protocol listed, be an instance of one of the classes
        listed (if any), and be a device rather than a signal unless ``expr``
        accepts signals. It must also not be excluded (by ``exclude_classes``,
        ``exclude_protocols``, or its registry ``path`` in ``exclude_devices``)
        unless it is included (likewise by the ``include_*`` lists). If
        ``only_devices`` is given, its ``path`` must be one of them.

        Its ``type_arguments`` must match ``expr``'s ``arguments`` (see
        :func:`same_type`), where it has them: a device whose argument isn't
        known isn't ruled out. A type variable argument must fit its
        declaration in ``variables``, and its type in ``bindings`` if bound
        there (e.g. by a device already chosen for another parameter).
        Any other kind of type is not satisfied.
        """
        expr = as_type(expr)
        if not isinstance(expr, DeviceType):
            return False
        if self.signal and not expr.signals:
            return False
        if not set(expr.protocols) <= set(self.protocols):
            return False
        if expr.classes and not any(c in self.classes for c in expr.classes):
            return False
        if expr.only_devices and path not in expr.only_devices:
            return False
        if not self._arguments_fit(expr, variables or {}, bindings or {}):
            return False
        return not self._listed(expr, "exclude", path) or self._listed(
            expr, "include", path
        )

    def _arguments_fit(
        self,
        expr: DeviceType,
        variables: Mapping[str, TypeVariable],
        bindings: Mapping[str, TypeExpr],
    ) -> bool:
        for generic, wanted in expr.arguments.items():
            for index, argument in enumerate(wanted):
                mine = self.type_argument(generic, index)
                if mine is None:
                    continue  # not known; don't rule it out
                if not isinstance(argument, TypeVariableType):
                    if not same_type(mine, argument):
                        return False
                    continue
                if (bound := bindings.get(argument.name)) is not None:
                    if not same_type(mine, bound):
                        return False
                declared = variables.get(argument.name)
                if declared is not None and not variable_admits(declared, mine):
                    return False
        return True

    def _listed(self, expr: DeviceType, prefix: str, path: str | None) -> bool:
        """Whether ``expr``'s ``{prefix}_*`` lists name this node."""
        classes, protocols, devices = (
            getattr(expr, f"{prefix}_{key}")
            for key in ("classes", "protocols", "devices")
        )
        return bool(
            set(classes) & set(self.classes)
            or set(protocols) & set(self.protocols)
            or (path is not None and path in devices)
        )

    def type_argument(self, generic: str, index: int = 0) -> TypeExpr | None:
        """Return argument ``index`` of ``generic`` for this node, if known."""
        arguments = self.type_arguments.get(generic, [])
        return arguments[index] if index < len(arguments) else None

    def child_path(self, path: str, key: str) -> str:
        """Return the path of child ``key`` of this node, at ``path``."""
        if self.index == "int":
            return f"{path}[{key}]"
        if self.index == "str":
            return f"{path}['{key}']"
        return f"{path}.{key}"


class TopLevelDevice(DeviceNode):
    """A top-level entry of a :class:`DeviceRegistry`."""

    aliases: list[Identifier] = Field(
        [], description="Other top-level names bound to the same object."
    )


class RegistryDelta(_Document):
    """Changes since ``base_revision``; ``changed`` replaces whole entries."""

    base_revision: Revision
    revision: Revision
    added: dict[Identifier, TopLevelDevice] = {}
    changed: dict[Identifier, TopLevelDevice] = {}
    removed: list[Identifier] = []


class DeviceRegistry(_Document):
    """The devices that exist, by top-level name, and what they can do."""

    revision: Revision = 0
    devices: dict[Identifier, TopLevelDevice] = Field(
        default_factory=dict, description="Top-level device name to device."
    )

    def __getitem__(self, name: str) -> TopLevelDevice:
        """Return the top-level device called ``name`` (not an alias)."""
        return self.devices[name]

    def __iter__(self) -> Iterator[str]:  # type: ignore[override]
        """Iterate over the top-level device names."""
        return iter(self.devices)

    def __len__(self) -> int:
        """Return the number of top-level devices."""
        return len(self.devices)

    def __contains__(self, name: object) -> bool:
        """Return True if there is a top-level device called ``name``."""
        return name in self.devices

    def canonical(self, name: str) -> str:
        """Return the registry key of top-level ``name``, which may be an alias.

        Raises
        ------
        KeyError
            If there is no such device.
        """
        if name in self.devices:
            return name
        for key, node in self.devices.items():
            if name in node.aliases:
                return key
        raise KeyError(name)

    def node(self, path: str) -> DeviceNode:
        """Return the node at ``path``; its top-level name may be an alias.

        Raises
        ------
        KeyError
            If ``path`` is malformed or names no node.
        """
        top = _TOP.match(path)
        if top is None:
            raise KeyError(path)
        node: DeviceNode = self.devices[self.canonical(top.group())]
        position = top.end()
        while position < len(path):
            step = _STEP.match(path, position)
            if step is None:
                raise KeyError(path)
            attribute, index, key = step.groups()
            name = attribute if attribute is not None else index or key
            # The step must use the syntax the node's children are addressed by.
            expected = {"int": index, "str": key}.get(node.index or "", attribute)
            if expected is None or name not in node.children:
                raise KeyError(path)
            node = node.children[name]
            position = step.end()
        return node

    def walk(self, *, signals: bool = True) -> Iterator[tuple[str, DeviceNode]]:
        """Yield ``(path, node)`` for every node, parents before their children."""

        def visit(path: str, node: DeviceNode) -> Iterator[tuple[str, DeviceNode]]:
            if signals or not node.signal:
                yield path, node
            for key, child in node.children.items():
                yield from visit(node.child_path(path, key), child)

        for name, node in self.devices.items():
            yield from visit(name, node)

    def find(
        self,
        expr: TypeExpr | Mapping[str, Any],
        variables: Mapping[str, TypeVariable] | None = None,
        bindings: Mapping[str, TypeExpr] | None = None,
    ) -> list[str]:
        """Return the paths of the nodes that satisfy ``device`` type ``expr``.

        ``variables`` are the plan's type variables, and ``bindings`` the types
        some are bound to so far; see :meth:`DeviceNode.satisfies`.
        """
        expr = as_type(expr)
        return [
            path
            for path, node in self.walk()
            if node.satisfies(expr, path, variables, bindings)
        ]

    def satisfies(self, path: str, expr: TypeExpr | Mapping[str, Any]) -> bool:
        """Return True if the node at ``path`` (maybe via an alias) fits ``expr``.

        Raises
        ------
        KeyError
            If ``path`` names no node.
        """
        node = self.node(path)
        top = _TOP.match(path)
        if top is None:  # node() already refused it
            raise KeyError(path)
        canonical = self.canonical(top.group()) + path[top.end() :]
        return node.satisfies(expr, canonical)

    def choices(self, expr: TypeExpr | Mapping[str, Any]) -> list[str]:
        """Return the paths a form could offer anywhere in type ``expr``."""
        paths = dict.fromkeys(p for t in device_types(expr) for p in self.find(t))
        return list(paths)

    def search(self, text: str, *, signals: bool = False) -> list[str]:
        """Return paths with ``text`` in the path, name or description; case ignored."""
        needle = text.lower()
        return [
            path
            for path, node in self.walk(signals=signals)
            if any(
                needle in h.lower()
                for h in (path, node.name or "", node.description or "")
            )
        ]

    def apply(self, delta: RegistryDelta | Mapping[str, Any]) -> DeviceRegistry:
        """Return this registry with a ``RegistryDelta`` applied.

        Raises
        ------
        ValueError
            If the delta is not based on this registry's revision; fetch the
            whole registry again instead.
        """
        if not isinstance(delta, RegistryDelta):
            delta = RegistryDelta.model_validate(delta)
        if delta.base_revision != self.revision:
            raise ValueError(
                f"Delta is based on revision {delta.base_revision}, not {self.revision}"
            )
        devices = dict(self.devices)
        for name in delta.removed:
            devices.pop(name, None)
        devices |= delta.added | delta.changed
        return self.model_copy(update={"devices": devices, "revision": delta.revision})

    @classmethod
    def from_namespace(
        cls, namespace: Mapping[str, Any], revision: int = 0, *, describe: bool = True
    ) -> DeviceRegistry:
        """Describe the devices in ``namespace``.

        See :func:`~bluesky_manifest.device_registry`.
        """
        from bluesky_manifest.generate import device_registry

        return cls.model_validate(
            device_registry(namespace, revision, describe=describe)
        )


for _model in (*TYPE_MODELS, TypeVariable, RecordField, DeviceNode, TopLevelDevice):
    _model.model_rebuild()
_TYPE_EXPR: TypeAdapter[TypeExpr] = TypeAdapter(TypeExpr)


def load_catalog(path: str | Path) -> tuple[PlanCatalog, DeviceRegistry]:
    """Read and validate a file written by :func:`~bluesky_manifest.write_catalog`."""
    with Path(path).open() as file:
        plans, devices = yaml.safe_load_all(file)
    return PlanCatalog.model_validate(plans), DeviceRegistry.model_validate(devices)
