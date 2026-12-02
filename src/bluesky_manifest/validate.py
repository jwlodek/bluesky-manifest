"""Validate plan calls against the plan catalog.

:func:`value_schema` turns a type expression into a JSON Schema (draft 2020-12)
for its values, and :func:`call_schema` combines the parameters of a plan into a
schema for a whole ``PlanCall``. A client in any language can check calls with
these schemas and an off-the-shelf validator; :func:`validate_call` does it in
Python with readable messages.

Pass a :class:`~bluesky_manifest.DeviceRegistry` to restrict device values to
the devices that satisfy each parameter. Without one, device paths are only
checked for the right form.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import jsonschema
from jsonschema.exceptions import ValidationError, best_match

from bluesky_manifest.model import (
    DeviceRegistry,
    PlanCatalog,
    PlanDescription,
    TypeExpr,
    Value,
)

#: JSON Schema dialect of the generated schemas.
DIALECT = "https://json-schema.org/draft/2020-12/schema"

_DEVICE_PATH = (
    r"^[A-Za-z_][A-Za-z0-9_]*"
    r"(\.[A-Za-z_][A-Za-z0-9_]*|\[[0-9]+\]|\['[A-Za-z0-9_]+'\])*$"
)
_POSITIONAL = ("positional_only", "positional_or_keyword")
_KEYWORD = ("positional_or_keyword", "keyword_only")


def _copy(expr: TypeExpr, schema: dict[str, Any], keys: Mapping[str, str]):
    for key, json_key in keys.items():
        if key in expr:
            schema[json_key] = expr[key]


def value_schema(
    expr: TypeExpr, registry: DeviceRegistry | None = None
) -> dict[str, Any]:
    """Return the JSON Schema of the values that type expression ``expr`` accepts.

    Parameters
    ----------
    expr : TypeExpr
        A type expression from the plan catalog.
    registry : DeviceRegistry, optional
        If given, ``device`` values must be the path of a device that satisfies
        the type.

    Notes
    -----
    A number's ``step`` is not checked: ``multipleOf`` on floats fails on
    rounding (``0.3`` is not a multiple of ``0.1`` in binary). An integer's is.
    """
    kind = expr.get("kind")
    schema: dict[str, Any]
    if kind == "number":
        schema = {"type": "number"}
        _copy(
            expr,
            schema,
            {
                "minimum": "minimum",
                "maximum": "maximum",
                "exclusive_minimum": "exclusiveMinimum",
                "exclusive_maximum": "exclusiveMaximum",
            },
        )
    elif kind == "integer":
        schema = {"type": "integer"}
        _copy(
            expr,
            schema,
            {"minimum": "minimum", "maximum": "maximum", "step": "multipleOf"},
        )
    elif kind == "boolean":
        schema = {"type": "boolean"}
    elif kind == "string":
        schema = {"type": "string"}
        _copy(
            expr,
            schema,
            {
                "min_length": "minLength",
                "max_length": "maxLength",
                "pattern": "pattern",
            },
        )
    elif kind == "literal":
        schema = {"enum": list(expr["values"])}
    elif kind == "enum":
        schema = {"enum": [c["value"] for c in expr["choices"]]}
    elif kind == "device":
        path: dict[str, Any] = {"type": "string", "pattern": _DEVICE_PATH}
        if registry is not None:
            path["enum"] = registry.find(expr)
        schema = _tagged("$device", path)
    elif kind == "plan":
        name: dict[str, Any] = {"type": "string"}
        if "names" in expr:
            name["enum"] = list(expr["names"])
        schema = _tagged("$plan", name)
    elif kind == "sequence":
        schema = {"type": "array", "items": value_schema(expr["items"], registry)}
        _copy(
            expr,
            schema,
            {"min_items": "minItems", "max_items": "maxItems", "unique": "uniqueItems"},
        )
    elif kind == "tuple":
        items = [value_schema(i, registry) for i in expr["items"]]
        schema = {
            "type": "array",
            "prefixItems": items,
            "items": False,
            "minItems": len(items),
        }
    elif kind == "mapping":
        schema = {
            "type": "object",
            "propertyNames": {"pattern": "^[^$]"},
            "additionalProperties": value_schema(expr["values"], registry),
        }
        _copy(
            expr, schema, {"min_items": "minProperties", "max_items": "maxProperties"}
        )
    elif kind == "union":
        schema = {"anyOf": [value_schema(o, registry) for o in expr["options"]]}
    elif kind == "optional":
        schema = {"anyOf": [{"type": "null"}, value_schema(expr["of"], registry)]}
    elif kind == "record":
        properties: dict[str, Any] = {"$record": {"const": expr["name"]}}
        required = ["$record"]
        for f in expr["fields"]:
            properties[f["name"]] = value_schema(f["type"], registry)
            if f["required"]:
                required.append(f["name"])
        schema = {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }
    else:  # "any", or a kind from a newer schema version.
        schema = {}
    return schema


def _tagged(tag: str, value: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {tag: value},
        "required": [tag],
        "additionalProperties": False,
    }


def call_schema(
    plan: PlanDescription, registry: DeviceRegistry | None = None
) -> dict[str, Any]:
    """Return the JSON Schema of a valid ``PlanCall`` of ``plan``.

    It checks every argument's value, that every required parameter is given
    exactly once (by position or by keyword), and that there are no unknown
    arguments.

    Parameters
    ----------
    plan : PlanDescription
        The plan being called.
    registry : DeviceRegistry, optional
        If given, device arguments must be devices that satisfy the parameter.
    """
    params = plan.parameters
    positional = [p for p in params if p.kind in _POSITIONAL]
    keyword = [p for p in params if p.kind in _KEYWORD]
    var_args = next((p for p in params if p.kind == "var_positional"), None)
    var_kwargs = next((p for p in params if p.kind == "var_keyword"), None)

    args: dict[str, Any] = {
        "type": "array",
        "prefixItems": [value_schema(p.type, registry) for p in positional],
        "items": value_schema(var_args.type, registry) if var_args else False,
    }
    kwargs: dict[str, Any] = {
        "type": "object",
        "properties": {p.name: value_schema(p.type, registry) for p in keyword},
        "additionalProperties": (
            value_schema(var_kwargs.type, registry) if var_kwargs else False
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
    return schema


def validate_call(
    catalog: PlanCatalog,
    call: Mapping[str, Value],
    registry: DeviceRegistry | None = None,
) -> list[str]:
    """Return what is wrong with ``PlanCall`` ``call``; an empty list if nothing.

    The checks are those of :func:`call_schema`. Messages name the argument,
    e.g. ``"positions[3]: 12.0 is greater than the maximum of 10"``.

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
    validator = jsonschema.Draft202012Validator(call_schema(plan, registry))
    messages = [
        f"{_label(plan, path)}: {message}"
        for error in validator.iter_errors(call)
        for path, message in _leaves(error)
    ]
    return list(dict.fromkeys(messages))


def _leaves(error: ValidationError) -> list[tuple[list[Any], str]]:
    """Return ``(path, message)`` for each problem behind ``error``.

    For an ``anyOf`` (a union or optional value), report the errors of the
    option the value was meant for, rather than "is not valid under any of the
    given schemas": among the options whose type the value has, the one with
    the fewest errors. If the value has none of the options' types, say so.
    """
    if not error.context:
        return [_message(error)]
    options: dict[Any, list[ValidationError]] = {}
    for e in error.context:
        options.setdefault(e.relative_schema_path[0], []).append(e)
    typed = [
        errors
        for errors in options.values()
        if not any(e.validator == "type" and not e.relative_path for e in errors)
    ]
    if typed:
        chosen = min(typed, key=len)
        return [leaf for e in chosen for leaf in _leaves(e)]
    types = [
        e.validator_value
        for errors in options.values()
        for e in errors
        if e.validator == "type" and not e.relative_path
    ]
    if len(types) == len(options):
        names = " or ".join(repr(t) for t in types)
        message = f"{_short_repr(error.instance)} is not of type {names}"
        return [(list(error.absolute_path), message)]
    best = best_match(error.context)
    return [(list(best.absolute_path), _shorten(best))]


def _message(error: ValidationError) -> tuple[list[Any], str]:
    """Return ``(path, message)`` for an error with no sub-errors."""
    path = list(error.absolute_path)
    if "propertyNames" in error.relative_schema_path:
        return path, f"key {error.instance!r} may not start with '$'"
    if error.validator == "required" and isinstance(error.schema, dict):
        record = error.schema.get("properties", {}).get("$record", {}).get("const")
        if record is not None and "$record" not in error.instance:
            return (
                path,
                f"expected a {record} record, got a plain object (no '$record')",
            )
    if error.validator == "const" and path[-1:] == ["$record"]:
        return path[:-1], (
            f"expected a {error.validator_value} record, not {error.instance!r}"
        )
    return path, _shorten(error)


def _short_repr(value: Any, limit: int = 60) -> str:
    text = repr(value)
    return text if len(text) <= limit else f"{text[: limit - 5]}...{text[-1]}"


def _shorten(error: ValidationError) -> str:
    """Return the message of ``error``, with a long value abbreviated."""
    return error.message.replace(repr(error.instance), _short_repr(error.instance))


def _structure_errors(plan: PlanDescription, call: Mapping[str, Any]) -> list[str]:
    """Check the shape of a call, so the schema's errors are about values only."""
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
        if p.required and p.name not in given and p.name not in kwargs:
            errors.append(f"{p.name}: missing required argument")
    return errors


def _label(plan: PlanDescription, path: list[Any]) -> str:
    """Name the argument at JSON ``path`` of a call, e.g. ``setup.detectors[0]``."""
    if len(path) < 2 or path[0] not in ("args", "kwargs"):
        return "call"
    if path[0] == "args":
        positional = [p for p in plan.parameters if p.kind in _POSITIONAL]
        index = path[1]
        if index < len(positional):
            label = positional[index].name
        else:
            var_args = next(p for p in plan.parameters if p.kind == "var_positional")
            label = f"{var_args.name}[{index - len(positional)}]"
    else:
        label = str(path[1])
    for step in path[2:]:
        label += f"[{step}]" if isinstance(step, int) else f".{step}"
    return label
