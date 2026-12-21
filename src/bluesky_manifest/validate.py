"""Validate plan calls against the plan catalog.

:func:`call_model` turns a plan's parameters into a pydantic model of its
arguments by name, so a Python client checks arguments by validating them::

    Model = catalog["line_scan"].call_model(registry)
    Model.model_validate({"detectors": [{"$device": "det"}], ...})

Values are JSON, as in a ``PlanCall`` document, and are checked strictly: no
``"5"`` for an int. :func:`call_schema` derives the JSON Schema of a whole
``PlanCall`` from the same model, for clients in other languages, and
:func:`validate_call` checks a ``PlanCall`` document and returns readable
messages.

Pass a :class:`~bluesky_manifest.DeviceRegistry` to restrict device values to
the devices that satisfy each parameter. Without one, device paths are only
checked for the right form.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    JsonValue,
    Strict,
    Tag,
    TypeAdapter,
    ValidationError,
    WithJsonSchema,
    create_model,
    model_validator,
)
from pydantic_core import PydanticCustomError

from bluesky_manifest.model import (
    AnyType,
    ArrayType,
    BooleanType,
    CyclerType,
    DeviceRegistry,
    DeviceType,
    EnumType,
    IntegerType,
    LiteralType,
    MappingType,
    NumberType,
    OptionalType,
    Parameter,
    PlanCatalog,
    PlanDescription,
    PlanType,
    RecordType,
    SequenceType,
    StringType,
    TupleType,
    TypeExpr,
    TypeVariable,
    TypeVariableType,
    UnionType,
    Value,
    as_type,
    same_type,
    type_mismatch,
    variable_admits,
    walk_types,
)
from bluesky_manifest.schema import DIALECT, tidy

_CONFIG = ConfigDict(strict=True, extra="forbid", regex_engine="python-re")
_DEVICE_PATH = (
    r"^[A-Za-z_][A-Za-z0-9_]*"
    r"(\.[A-Za-z_][A-Za-z0-9_]*|\[[0-9]+\]|\['[A-Za-z0-9_]+'\])*$"
)
_POSITIONAL = ("positional_only", "positional_or_keyword")
_KEYWORD = ("positional_or_keyword", "keyword_only")
# Union options are tagged so validation only tries the option a value is meant
# for; the tags appear in error locations, and are dropped from messages.
_TAG = "option:"
_TAGS = ("$device", "$plan", "$record")


# -- Type expressions to pydantic types -----------------------------------------


class _Types:
    """Build the pydantic type of each type expression, with one registry."""

    def __init__(
        self,
        registry: DeviceRegistry | None,
        variables: Mapping[str, TypeVariable] | None = None,
        bindings: Mapping[Any, TypeExpr] | None = None,
        arguments: Mapping[str, Any] | None = None,
    ):
        self.registry = registry
        # The plan's type variables, and what a call's devices and values bind
        # them to (see _solve); a ``per_group`` variable is bound per group.
        self.variables = variables or {}
        self.bindings = bindings or {}
        self.arguments = arguments
        self.group_index: int | None = None
        self.parameter: str | None = None
        self.models: dict[str, type[BaseModel]] = {}
        self.names: set[str] = set()

    def _type_variable(self, expr: TypeVariableType) -> Any:
        declared = self.variables.get(expr.name)
        key = _key(expr.name, declared, self.group_index)
        if (bound := self.bindings.get(key)) is not None:
            return self(bound)
        if declared is not None and declared.options:
            return self(UnionType(kind="union", options=declared.options))
        if declared is not None and declared.bound is not None:
            return self(declared.bound)
        return JsonValue

    def __call__(self, expr: TypeExpr) -> Any:  # noqa: C901 - one case per kind
        if isinstance(expr, NumberType):
            # A float step isn't checked: 0.3 is not a binary multiple of 0.1.
            limits = Field(
                ge=expr.minimum,
                le=expr.maximum,
                gt=expr.exclusive_minimum,
                lt=expr.exclusive_maximum,
            )
            return Annotated[float, limits]
        if isinstance(expr, IntegerType):
            limits = Field(ge=expr.minimum, le=expr.maximum, multiple_of=expr.step)
            return Annotated[int, limits]
        if isinstance(expr, BooleanType):
            return bool
        if isinstance(expr, StringType):
            limits = Field(
                min_length=expr.min_length,
                max_length=expr.max_length,
                pattern=expr.pattern,
            )
            return Annotated[str, limits]
        if isinstance(expr, LiteralType):
            return Literal[tuple(expr.values)]  # type: ignore[valid-type]
        if isinstance(expr, EnumType):
            return Literal[tuple(c.value for c in expr.choices)]  # type: ignore[valid-type]
        if isinstance(expr, DeviceType):
            return self._device(expr)
        if isinstance(expr, PlanType):
            name: Any = Literal[tuple(expr.names)] if expr.names else str  # type: ignore[valid-type]
            return self._model("PlanRef", expr, {"name": (name, Field(alias="$plan"))})
        if isinstance(expr, SequenceType):
            limits = Field(min_length=expr.min_items, max_length=expr.max_items)
            items = list[self(expr.items)]  # type: ignore[misc]
            if expr.unique:
                unique = Field(json_schema_extra={"uniqueItems": True})
                return Annotated[items, limits, unique, AfterValidator(_unique)]
            return Annotated[items, limits]
        if isinstance(expr, ArrayType):
            nested = self(expr.items)
            for dimension in reversed(range(expr.dimensions)):
                size = expr.size(dimension)
                nested = Annotated[
                    list[nested],  # type: ignore[valid-type]
                    Field(min_length=size, max_length=size),
                ]
            return nested
        if isinstance(expr, TupleType):
            items = (
                tuple[tuple(self(i) for i in expr.items)] if expr.items else tuple[()]
            )  # type: ignore[misc]
            return Annotated[items, Strict(False)]
        if isinstance(expr, MappingType):
            key = Annotated[str, Field(pattern=r"^[^$]")]
            limits = Field(min_length=expr.min_items, max_length=expr.max_items)
            return Annotated[dict[key, self(expr.values)], limits]  # type: ignore[valid-type]
        if isinstance(expr, UnionType | OptionalType):
            return self._union(expr)
        if isinstance(expr, RecordType):
            return self._record(expr)
        if isinstance(expr, CyclerType):
            return self._cycler(expr)
        if isinstance(expr, TypeVariableType):
            return self._type_variable(expr)
        assert isinstance(expr, AnyType)
        return JsonValue

    def _cycler(self, expr: CyclerType) -> Any:
        # One tuple per group; validate_call groups a call's flat *args.
        groups = Field(min_length=expr.min_groups, max_length=expr.max_groups)
        refers = any(
            isinstance(t, TypeVariableType)
            and getattr(self.variables.get(t.name), "per_group", False)
            for item in expr.types
            for t, _ in walk_types(item)
        )
        given = self._given_groups()
        if not refers or given is None or not self.bindings:
            group = tuple[tuple(self(i) for i in expr.types)]  # type: ignore[misc]
            return Annotated[list[Annotated[group, Strict(False)]], groups]
        # Each group has its own type variables, so its own types.
        resolved = []
        for index in range(len(given)):
            self.group_index = index
            try:
                resolved.append(tuple[tuple(self(i) for i in expr.types)])  # type: ignore[misc]
            finally:
                self.group_index = None
        whole = tuple[tuple(Annotated[g, Strict(False)] for g in resolved)]  # type: ignore[misc]
        return Annotated[whole, Strict(False)]

    def _given_groups(self) -> list[list[Any]] | None:
        """Return the call's groups of ``*args``, if it was given as groups."""
        if self.arguments is None or self.parameter is None:
            return None
        value = self.arguments.get(self.parameter)
        if isinstance(value, list | tuple) and all(
            isinstance(g, list | tuple) for g in value
        ):
            return [list(g) for g in value]
        return None

    def _model(
        self,
        name: str,
        expr: TypeExpr,
        fields: dict[str, Any],
        validators: dict[str, Any] | None = None,
        doc: str | None = None,
    ) -> type[BaseModel]:
        """Return a model of ``expr``, made once per distinct expression."""
        key = expr.model_dump_json() + json.dumps(self.group_index)
        if key not in self.models:
            unique, n = name, 1
            while unique in self.names:
                n += 1
                unique = f"{name}{n}"
            self.names.add(unique)
            model = create_model(
                unique,
                __config__=_CONFIG,
                __doc__=doc,
                __validators__=validators,
                **fields,
            )
            self.models[key] = model
        return self.models[key]

    def _device(self, expr: DeviceType) -> type[BaseModel]:
        path: Any = Annotated[str, Field(pattern=_DEVICE_PATH)]
        if self.registry is None and expr.only_devices:
            path = Literal[tuple(expr.only_devices)]  # type: ignore[valid-type]
        elif self.registry is not None:
            paths = self.registry.find(expr, self.variables)
            if paths:
                path = Literal[tuple(paths)]  # type: ignore[valid-type]
            else:
                path = Annotated[
                    str, AfterValidator(_no_device), WithJsonSchema({"enum": []})
                ]
        return self._model(
            "DeviceRef",
            expr,
            {"path": (path, Field(alias="$device"))},
            doc="A device, by its path in the registry.",
        )

    def _record(self, expr: RecordType) -> type[BaseModel]:
        fields: dict[str, Any] = {
            "record": (Literal[expr.name], Field(alias="$record"))
        }
        for f in expr.fields:
            fields[_attribute(f.name)] = (self(f.type), _field(f.name, f.required, f))
        return self._model(
            expr.name.rsplit(".", 1)[-1],
            expr,
            fields,
            validators={"check_record": model_validator(mode="before")(_check(expr))},
            doc=expr.description,
        )

    def _union(self, expr: UnionType | OptionalType) -> Any:
        options = _options(expr)
        if len(options) == 1:
            return self(options[0])
        tagged = tuple(
            Annotated[self(o), Tag(f"{_TAG}{i}")] for i, o in enumerate(options)
        )
        expected = " or ".join(
            repr(t) for t in dict.fromkeys(t for o in options for t in _json_types(o))
        )
        return Annotated[
            _union_of(tagged),
            Discriminator(
                _discriminator(options),
                custom_error_type="union_type",
                custom_error_message="is not of type {expected}",
                custom_error_context={"expected": expected},
            ),
        ]


def _union_of(options: tuple[Any, ...]) -> Any:
    union = options[0]
    for option in options[1:]:
        union = union | option
    return union


def _attribute(name: str) -> str:
    """Return the model attribute for ``name``; the alias is always ``name``."""
    clashes = name.startswith(("model_", "_")) or hasattr(BaseModel, name)
    return f"{name}_" if clashes or name == "record" else name


def _field(name: str, required: bool, entry: Parameter | Any) -> Any:
    if required:
        return Field(alias=name)
    if entry.has_default:
        return Field(entry.default, alias=name)
    # Left out: the plan or record supplies its own default.
    return Field(default_factory=lambda: None, alias=name)


def _options(expr: TypeExpr) -> list[TypeExpr]:
    """Return the options of a union or optional type, flattened."""
    if isinstance(expr, OptionalType):
        return [LiteralType(kind="literal", values=[None]), *_options(expr.of)]
    if isinstance(expr, UnionType):
        return [o for option in expr.options for o in _options(option)]
    return [expr]


def _json_types(expr: TypeExpr) -> list[str]:
    """Return the JSON types of the values ``expr`` accepts."""
    if isinstance(expr, LiteralType | EnumType):
        values = (
            expr.values
            if isinstance(expr, LiteralType)
            else [c.value for c in expr.choices]
        )
        return list(dict.fromkeys(_json_type(v) for v in values))
    if isinstance(expr, SequenceType | ArrayType | TupleType | CyclerType):
        return ["array"]
    if isinstance(expr, DeviceType | PlanType | RecordType | MappingType):
        return ["object"]
    return [expr.kind]


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "array" if isinstance(value, list | tuple) else "object"


def _fit(expr: TypeExpr, value: Any) -> int:
    """Return how well ``value`` fits ``expr``: 2 meant for it, 1 maybe, 0 not."""
    kind = _json_type(value)
    if isinstance(expr, LiteralType | EnumType):
        values = (
            expr.values
            if isinstance(expr, LiteralType)
            else [c.value for c in expr.choices]
        )
        if any(_json_type(v) == kind and v == value for v in values):
            return 2
        return int(kind in _json_types(expr))
    if isinstance(expr, NumberType):
        return 2 if kind in ("number", "integer") else 0
    if isinstance(expr, AnyType):
        return 1
    if kind != "object":
        return 2 if kind in _json_types(expr) else 0
    tags = {t for t in _TAGS if t in value}
    if isinstance(expr, DeviceType | PlanType):
        return 2 if f"${expr.kind}" in tags else 0
    if isinstance(expr, RecordType):
        if value.get("$record") == expr.name:
            return 2
        return int(not tags - {"$record"})
    if isinstance(expr, MappingType):
        return 1 if tags else 2
    return 0


def _discriminator(options: list[TypeExpr]) -> Callable[[Any], str | None]:
    def choose(value: Any) -> str | None:
        fits = [_fit(o, value) for o in options]
        best = max(fits)
        return f"{_TAG}{fits.index(best)}" if best else None

    return choose


def _check(expr: RecordType) -> Callable[[Any], Any]:
    def check(value: Any) -> Any:
        if isinstance(value, dict):
            given = value.get("$record")
            if given is None:
                raise PydanticCustomError(
                    "record_untagged",
                    "expected a {record} record, got a plain object (no '$record')",
                    {"record": expr.name},
                )
            if given != expr.name:
                raise PydanticCustomError(
                    "record_type",
                    "expected a {record} record, not {given}",
                    {"record": expr.name, "given": repr(given)},
                )
        return value

    return check


def _unique(items: list[Any]) -> list[Any]:
    encoded = [json.dumps(i, sort_keys=True) for i in items]
    if len(set(encoded)) != len(encoded):
        raise PydanticCustomError("unique", "has duplicate items")
    return items


def _no_device(path: str) -> str:
    raise PydanticCustomError("no_device", "no device in the registry fits")


# -- Public API -------------------------------------------------------------------


def call_model(
    plan: PlanDescription, registry: DeviceRegistry | None = None
) -> type[BaseModel]:
    """Return a pydantic model of ``plan``'s arguments, by parameter name.

    Validating a dict of JSON values with it checks every argument's type,
    bounds, lengths, patterns and choices, that required arguments are given,
    and that there are no unknown ones. A ``*args`` parameter takes a list and
    a ``**kwargs`` parameter a dict. A ``cycler`` ``*args`` parameter takes a
    list of groups. With a ``registry``, a ``type_argument`` value is checked
    against the type argument of the device chosen for it, e.g. ``mv``'s values
    against what each motor's ``set()`` takes; otherwise against its fallback.
    Fields are named after the parameters (with ``_`` appended to the few that
    clash with ``BaseModel``, e.g. ``json``).

    Parameters
    ----------
    plan : PlanDescription
        The plan being called.
    registry : DeviceRegistry, optional
        If given, device arguments must be devices that satisfy the parameter.
    """
    model = _call_model(plan, registry)
    if not plan.type_variables:
        return model

    def solve_type_variables(data: Any) -> Any:
        # Bind the type variables from the devices and values given, then
        # validate with them.
        if isinstance(data, Mapping):
            bindings, errors = _solve(plan, data, registry)
            if errors:
                raise PydanticCustomError(
                    "type_variable", "{errors}", {"errors": "; ".join(errors)}
                )
            _call_model(plan, registry, bindings, data).model_validate(data)
        return data

    validators: dict[str, Any] = {
        "solve_type_variables": model_validator(mode="before")(solve_type_variables)
    }
    return create_model(
        plan.name, __base__=model, __doc__=plan.description, __validators__=validators
    )


def _call_model(
    plan: PlanDescription,
    registry: DeviceRegistry | None,
    bindings: Mapping[Any, TypeExpr] | None = None,
    arguments: Mapping[str, Any] | None = None,
) -> type[BaseModel]:
    types = _Types(registry, plan.type_variables, bindings, arguments)
    fields: dict[str, Any] = {}
    for p in plan.parameters:
        types.parameter = p.name
        annotation = types(p.type)
        attribute = _attribute(p.name)
        if p.kind == "var_positional" and isinstance(p.type, CyclerType):
            default = Field(alias=p.name) if p.required else Field([], alias=p.name)
            fields[attribute] = (annotation, default)
        elif p.kind == "var_positional":
            fields[attribute] = (list[annotation], Field([], alias=p.name))  # type: ignore[valid-type]
        elif p.kind == "var_keyword":
            fields[attribute] = (dict[str, annotation], Field({}, alias=p.name))  # type: ignore[valid-type]
        else:
            fields[attribute] = (annotation, _field(p.name, p.required, p))
    return create_model(
        plan.name, __config__=_CONFIG, __doc__=plan.description, **fields
    )


def value_schema(
    expr: TypeExpr | Mapping[str, Any], registry: DeviceRegistry | None = None
) -> dict[str, Any]:
    """Return the JSON Schema of the values that type expression ``expr`` accepts.

    Parameters
    ----------
    expr : TypeExpr
        A type expression from the plan catalog.
    registry : DeviceRegistry, optional
        If given, ``device`` values must be the path of a device that satisfies
        the type.
    """
    annotation = _Types(registry)(as_type(expr))
    return tidy(TypeAdapter(annotation).json_schema(ref_template="#/$defs/{model}"))


def call_schema(
    plan: PlanDescription, registry: DeviceRegistry | None = None
) -> dict[str, Any]:
    """Return the JSON Schema of a valid ``PlanCall`` of ``plan``.

    It is :func:`call_model`'s schema, rearranged into ``args`` and ``kwargs``:
    it also checks that every required parameter is given exactly once (by
    position or by keyword), and that there are no unknown arguments.

    Parameters
    ----------
    plan : PlanDescription
        The plan being called.
    registry : DeviceRegistry, optional
        If given, device arguments must be devices that satisfy the parameter.
    """
    model = call_model(plan, registry)
    generated = tidy(model.model_json_schema(ref_template="#/$defs/{model}"))
    properties = generated["properties"]
    params = plan.parameters
    positional = [p for p in params if p.kind in _POSITIONAL]
    keyword = [p for p in params if p.kind in _KEYWORD]
    var_args = next((p for p in params if p.kind == "var_positional"), None)
    var_kwargs = next((p for p in params if p.kind == "var_keyword"), None)

    args: dict[str, Any] = {
        "type": "array",
        "prefixItems": [properties[p.name] for p in positional],
        "items": properties[var_args.name]["items"] if var_args else False,
    }
    if var_args is not None and isinstance(var_args.type, CyclerType):
        # JSON Schema can't say "repeating groups", so this only checks that
        # each argument fits some item of a group, and the fewest arguments.
        group = properties[var_args.name]["items"]["prefixItems"]
        args["items"] = {"anyOf": list({json.dumps(g): g for g in group}.values())}
        size = len(var_args.type.items)
        if var_args.type.min_groups:
            args["minItems"] = len(positional) + size * var_args.type.min_groups
    kwargs: dict[str, Any] = {
        "type": "object",
        "properties": {p.name: properties[p.name] for p in keyword},
        "additionalProperties": (
            properties[var_kwargs.name]["additionalProperties"] if var_kwargs else False
        ),
    }

    rules: list[dict[str, Any]] = []
    for i, p in enumerate(positional):
        by_position = {
            "required": ["args"],
            "properties": {"args": {"minItems": i + 1}},
        }
        by_keyword = {
            "required": ["kwargs"],
            "properties": {"kwargs": {"required": [p.name]}},
        }
        if p.kind == "positional_or_keyword":
            rules.append({"not": {"allOf": [by_position, by_keyword]}})
            if p.required:
                rules.append({"anyOf": [by_position, by_keyword]})
        elif p.required:
            rules.append(by_position)
    for p in keyword:
        if p.kind == "keyword_only" and p.required:
            rules.append(
                {
                    "required": ["kwargs"],
                    "properties": {"kwargs": {"required": [p.name]}},
                }
            )

    schema: dict[str, Any] = {
        "$schema": DIALECT,
        "title": f"Call of {plan.name}",
        "type": "object",
        "properties": {"plan": {"const": plan.name}, "args": args, "kwargs": kwargs},
        "required": ["plan"],
        "additionalProperties": False,
    }
    if rules:
        schema["allOf"] = rules
    if "$defs" in generated:
        schema["$defs"] = generated["$defs"]
    return schema


def validate_call(
    catalog: PlanCatalog,
    call: Mapping[str, Value],
    registry: DeviceRegistry | None = None,
) -> list[str]:
    """Return what is wrong with ``PlanCall`` ``call``; an empty list if nothing.

    Positional arguments are matched to parameter names, then validated with
    :func:`call_model`. Messages name the argument, e.g.
    ``"positions[3]: 12.0 is greater than the maximum of 10"``.

    Parameters
    ----------
    catalog : PlanCatalog
        The plans that may be called.
    call : Mapping[str, Value]
        The ``PlanCall`` document: ``plan``, and optionally ``args`` and ``kwargs``.
    registry : DeviceRegistry, optional
        If given, device arguments must be devices that satisfy the parameter.
    """
    name = call.get("plan")
    if not isinstance(name, str) or name not in catalog:
        return [f"unknown plan {name!r}"]
    plan = catalog[name]
    errors = _structure_errors(plan, call)
    if errors:
        return errors
    try:
        call_model(plan, registry).model_validate(_bind(plan, call))
    except ValidationError as error:
        var_kwargs = {p.name for p in plan.parameters if p.kind == "var_keyword"}
        cyclers = {
            p.name: len(p.type.items)
            for p in plan.parameters
            if isinstance(p.type, CyclerType)
        }
        messages = [_message(e, var_kwargs, cyclers) for e in error.errors()]
        return list(dict.fromkeys(messages))
    return []


# -- Type variables ---------------------------------------------------------------


def _key(name: str, declared: TypeVariable | None, group: int | None) -> Any:
    """Return the binding key of a use of ``name``: per group if declared so."""
    return (name, group) if declared is not None and declared.per_group else name


class _Uses:
    """The devices and values a call gives each type variable."""

    def __init__(self, plan: PlanDescription, registry: DeviceRegistry | None):
        self.variables = plan.type_variables
        self.registry = registry
        # key -> [(type argument, device path, parameter)]
        self.devices: dict[Any, list[tuple[TypeExpr, str, str]]] = {}
        # key -> [(value, parameter)]
        self.values: dict[Any, list[tuple[Any, str]]] = {}

    def visit(self, expr: TypeExpr, value: Any, parameter: str, group: int | None):
        """Record the uses in ``expr`` with their part of ``value``."""
        if isinstance(expr, TypeVariableType):
            key = _key(expr.name, self.variables.get(expr.name), group)
            self.values.setdefault(key, []).append((value, parameter))
        elif isinstance(expr, DeviceType):
            self._device(expr, value, parameter, group)
        elif isinstance(expr, OptionalType):
            if value is not None:
                self.visit(expr.of, value, parameter, group)
        elif isinstance(expr, SequenceType) and isinstance(value, list):
            for item in value:
                self.visit(expr.items, item, parameter, group)
        elif isinstance(expr, TupleType) and isinstance(value, list):
            for item_expr, item in zip(expr.items, value, strict=False):
                self.visit(item_expr, item, parameter, group)
        elif isinstance(expr, MappingType) and isinstance(value, Mapping):
            for item in value.values():
                self.visit(expr.values, item, parameter, group)
        elif isinstance(expr, RecordType) and isinstance(value, Mapping):
            for f in expr.fields:
                if f.name in value:
                    self.visit(f.type, value[f.name], parameter, group)
        elif isinstance(expr, CyclerType) and isinstance(value, list):
            for index, values in enumerate(value):
                if isinstance(values, list | tuple):
                    for item_expr, item in zip(expr.types, values, strict=False):
                        self.visit(item_expr, item, parameter, index)
        # Which option of a union a value is for isn't known: it binds nothing.

    def _device(self, expr: DeviceType, value: Any, parameter: str, group: int | None):
        path = value.get("$device") if isinstance(value, Mapping) else None
        if self.registry is None or not isinstance(path, str):
            return
        try:
            node = self.registry.node(path)
        except KeyError:
            return
        for generic, arguments in expr.arguments.items():
            for index, argument in enumerate(arguments):
                mine = node.type_argument(generic, index)
                if isinstance(argument, TypeVariableType) and mine is not None:
                    declared = self.variables.get(argument.name)
                    key = _key(argument.name, declared, group)
                    self.devices.setdefault(key, []).append((mine, path, parameter))


def _solve(
    plan: PlanDescription,
    arguments: Mapping[str, Any],
    registry: DeviceRegistry | None,
) -> tuple[dict[Any, TypeExpr], list[str]]:
    """Bind the plan's type variables for a call's ``arguments``, by name.

    A variable is bound by the type arguments of the devices that use it, which
    must agree and fit its declaration. Otherwise, if it has ``options``, by the
    first option all its values fit. Returns the bindings and what's wrong.
    """
    uses = _Uses(plan, registry)
    for p in plan.parameters:
        if p.name in arguments:
            uses.visit(p.type, arguments[p.name], p.name, None)
    bindings: dict[Any, TypeExpr] = {}
    errors: list[str] = []
    for key in dict.fromkeys([*uses.devices, *uses.values]):
        name = key[0] if isinstance(key, tuple) else key
        declared = plan.type_variables.get(name)
        if found := uses.devices.get(key):
            (bound, first, parameter), *others = found
            for other, path, other_parameter in others:
                if not same_type(other, bound):
                    errors.append(
                        f"{other_parameter}: {path!r} takes {_kind(other)}, but "
                        f"{first!r} ({parameter}) takes {_kind(bound)}"
                    )
            if declared is not None and not variable_admits(declared, bound):
                errors.append(
                    f"{parameter}: {first!r} takes {_kind(bound)}, not allowed here"
                )
            bindings[key] = bound
        elif declared is not None and declared.options and key in uses.values:
            values = uses.values[key]
            option = next(
                (
                    o
                    for o in declared.options
                    if all(type_mismatch(o, v) is None for v, _ in values)
                ),
                None,
            )
            if option is not None:
                bindings[key] = option
                continue
            names = ", ".join(dict.fromkeys(p for _, p in values))
            given = ", ".join(_short_repr(v, 20) for v, _ in values)
            kinds = [_kind(o) for o in declared.options]
            choices = f"{', '.join(kinds[:-1])} or {kinds[-1]}"
            errors.append(
                f"{names}: must all be the same one of {choices} (got {given})"
            )
    return bindings, errors


def _kind(expr: TypeExpr) -> str:
    if isinstance(expr, EnumType | RecordType):
        return expr.name.rsplit(".", 1)[-1]
    return expr.kind


# -- Calls and messages ---------------------------------------------------------


def _bind(plan: PlanDescription, call: Mapping[str, Any]) -> dict[str, Any]:
    """Return the arguments of ``call`` by parameter name."""
    args = list(call.get("args", []))
    params = plan.parameters
    positional = [p for p in params if p.kind in _POSITIONAL]
    bound = {p.name: a for p, a in zip(positional, args, strict=False)}
    var_args = next((p for p in params if p.kind == "var_positional"), None)
    if var_args is not None:
        rest = args[len(positional) :]
        if isinstance(var_args.type, CyclerType):
            size = len(var_args.type.items)
            rest = [rest[i : i + size] for i in range(0, len(rest), size)]
        bound[var_args.name] = rest
    var_kwargs = next((p for p in params if p.kind == "var_keyword"), None)
    keyword = {p.name for p in params if p.kind in _KEYWORD}
    for key, value in call.get("kwargs", {}).items():
        if key in keyword or var_kwargs is None:
            bound[key] = value
        else:
            bound.setdefault(var_kwargs.name, {})[key] = value
    return bound


def _structure_errors(plan: PlanDescription, call: Mapping[str, Any]) -> list[str]:
    """Check the shape of a call, so the model's errors are about values only."""
    args = call.get("args", [])
    kwargs = call.get("kwargs", {})
    if not isinstance(args, list):
        return ["args: must be a list"]
    if not isinstance(kwargs, Mapping):
        return ["kwargs: must be an object"]
    extra = sorted(set(call) - {"plan", "args", "kwargs"})
    errors = [f"unexpected key {k!r}" for k in extra]
    params = plan.parameters
    positional = [p for p in params if p.kind in _POSITIONAL]
    keyword = {p.name for p in params if p.kind in _KEYWORD}
    has_var_args = any(p.kind == "var_positional" for p in params)
    has_var_kwargs = any(p.kind == "var_keyword" for p in params)
    if len(args) > len(positional) and not has_var_args:
        errors.append(
            f"{plan.name} takes {len(positional)} positional arguments, not {len(args)}"
        )
    given = {p.name for p in positional[: len(args)]}
    for key in kwargs:
        if key in given:
            errors.append(f"{key}: given by position and by keyword")
        elif key not in keyword and not has_var_kwargs:
            errors.append(f"{key}: unexpected argument")
    for p in params:
        if p.kind == "var_positional":
            continue
        if p.required and p.name not in given and p.name not in kwargs:
            errors.append(f"{p.name}: missing required argument")
    cycler = next((p for p in params if isinstance(p.type, CyclerType)), None)
    if cycler is not None:
        errors += _group_errors(cycler, len(args) - len(positional))
    return errors


def _group_errors(param: Parameter, count: int) -> list[str]:
    """Check the number of ``*args`` makes whole groups, as many as allowed."""
    expr = param.type
    assert isinstance(expr, CyclerType)
    size, count = len(expr.items), max(count, 0)
    pattern = ", ".join(
        item.ui.label if item.ui and item.ui.label else _kind_label(item.type)
        for item in expr.items
    )
    if count % size:
        return [
            f"{param.name}: {count} arguments don't make whole groups of "
            f"{size} ({pattern})"
        ]
    groups = count // size
    if groups < expr.min_groups:
        return [
            f"{param.name}: needs at least {expr.min_groups} group(s) of ({pattern})"
        ]
    if expr.max_groups is not None and groups > expr.max_groups:
        return [
            f"{param.name}: takes at most {expr.max_groups} group(s) of ({pattern})"
        ]
    return []


def _kind_label(expr: TypeExpr) -> str:
    if isinstance(expr, DeviceType):
        return "device"
    if isinstance(expr, EnumType | RecordType):
        return expr.name.rsplit(".", 1)[-1]
    return expr.kind


_TYPE_ERRORS = {
    "int_type": "integer",
    "float_type": "number",
    "string_type": "string",
    "bool_type": "boolean",
    "list_type": "array",
    "tuple_type": "array",
    "dict_type": "object",
    "model_type": "object",
    "model_attributes_type": "object",
    "none_required": "null",
}


def _message(
    error: Any, var_kwargs: set[str], cyclers: Mapping[str, int] | None = None
) -> str:
    """Return ``"<argument>: <problem>"`` for one pydantic error."""
    loc = [s for s in error["loc"] if not (isinstance(s, str) and s.startswith(_TAG))]
    size = (cyclers or {}).get(loc[0]) if loc else None
    if size and len(loc) >= 3 and isinstance(loc[1], int) and isinstance(loc[2], int):
        # Name a grouped *args item by its position in the call: args[4].
        loc = [loc[0], loc[1] * size + loc[2], *loc[3:]]
    kind = error["type"]
    ctx = error.get("ctx") or {}
    value = _short_repr(error["input"])
    ctx = {k: _number(v) for k, v in ctx.items()}
    if loc[-1:] == ["[key]"]:
        loc, text = loc[:-2], f"key {error['input']!r} may not start with '$'"
    elif kind in _TYPE_ERRORS:
        text = f"{value} is not of type {_TYPE_ERRORS[kind]!r}"
    elif kind == "union_type":
        text = f"{value} is not of type {ctx['expected']}"
    elif kind == "literal_error":
        text = f"{value} is not {ctx['expected']}"
    elif kind == "greater_than_equal":
        text = f"{value} is less than the minimum of {ctx['ge']}"
    elif kind == "less_than_equal":
        text = f"{value} is greater than the maximum of {ctx['le']}"
    elif kind == "greater_than":
        text = f"{value} is less than or equal to the minimum of {ctx['gt']}"
    elif kind == "less_than":
        text = f"{value} is greater than or equal to the maximum of {ctx['lt']}"
    elif kind == "multiple_of":
        text = f"{value} is not a multiple of {ctx['multiple_of']}"
    elif kind == "string_pattern_mismatch":
        text = f"{value} does not match {ctx['pattern']!r}"
    elif kind in ("too_short", "string_too_short") and ctx.get("min_length") == 1:
        text = f"{value} should be non-empty"
    elif kind == "too_short":
        text = f"{value} has fewer than {ctx['min_length']} items"
    elif kind == "too_long":
        text = f"{value} has more than {ctx['max_length']} items"
    elif kind == "string_too_short":
        text = f"{value} is shorter than {ctx['min_length']} characters"
    elif kind == "string_too_long":
        text = f"{value} is longer than {ctx['max_length']} characters"
    elif kind == "missing":
        text = "missing required field"
    elif kind == "extra_forbidden":
        text = "unexpected field"
    else:
        text = error["msg"]
    if len(loc) > 1 and loc[0] in var_kwargs:
        loc = loc[1:]
    return f"{_label(loc)}: {text}" if loc else text


def _label(loc: list[Any]) -> str:
    """Name the argument at ``loc``, e.g. ``setup.detectors[0]``."""
    label = str(loc[0])
    for step in loc[1:]:
        if isinstance(step, int):
            label += f"[{step}]"
        elif step.isidentifier() or step.startswith("$"):
            label += f".{step}"
        else:
            label += f"[{step!r}]"
    return label


def _number(value: Any) -> Any:
    """Return a bound as written: pydantic makes a float's bounds floats."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _short_repr(value: Any, limit: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= limit else f"{text[: limit - 5]}...{text[-1]}"
