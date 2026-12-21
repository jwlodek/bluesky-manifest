"""Generate the JSON Schema of the catalog documents from the pydantic models.

The schema is committed at :data:`SCHEMA_PATH` for clients in other languages.
After changing a model, regenerate it with::

    uv run bluesky-manifest-schema
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic.json_schema import JsonSchemaMode, models_json_schema

from bluesky_manifest.model import (
    SCHEMA_VERSION,
    TYPE_MODELS,
    DeviceRegistry,
    PlanCall,
    PlanCatalog,
    RegistryDelta,
)

#: The JSON Schema (draft 2020-12) of the catalog documents.
SCHEMA_PATH = Path(__file__).parent / "schemas" / "plan_device_catalog.schema.json"

DIALECT = "https://json-schema.org/draft/2020-12/schema"
_REF = "#/$defs/{model}"
_DOCUMENTS = (PlanCatalog, DeviceRegistry, RegistryDelta, PlanCall)
_DEVICE_PATH = (
    r"^[A-Za-z_][A-Za-z0-9_]*"
    r"(\.[A-Za-z_][A-Za-z0-9_]*|\[[0-9]+\]|\['[A-Za-z0-9_]+'\])*$"
)
_QUALIFIED_NAME = r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$"

# Values are plain JSON in the models (so Python clients get plain data), but
# the schema spells out the tagged objects.
_VALUE_DEFS: dict[str, Any] = {
    "Value": {
        "description": "A parameter or field value. Plain JSON, except that "
        "device, plan and record values are tagged objects. Plain objects "
        "(mapping values) may not have keys starting with '$'.",
        "anyOf": [
            {"type": ["null", "boolean", "number", "string"]},
            {"type": "array", "items": {"$ref": "#/$defs/Value"}},
            {"$ref": "#/$defs/DeviceRef"},
            {"$ref": "#/$defs/PlanRef"},
            {"$ref": "#/$defs/RecordValue"},
            {
                "type": "object",
                "propertyNames": {"pattern": "^[^$]"},
                "additionalProperties": {"$ref": "#/$defs/Value"},
            },
        ],
    },
    "DeviceRef": {
        "type": "object",
        "properties": {"$device": {"type": "string", "pattern": _DEVICE_PATH}},
        "required": ["$device"],
        "additionalProperties": False,
    },
    "PlanRef": {
        "type": "object",
        "properties": {"$plan": {"type": "string"}},
        "required": ["$plan"],
        "additionalProperties": False,
    },
    "RecordValue": {
        "description": "'$record' names the record type; the other keys are its "
        "fields.",
        "type": "object",
        "properties": {"$record": {"type": "string", "pattern": _QUALIFIED_NAME}},
        "required": ["$record"],
        "propertyNames": {"pattern": "^(\\$record|[A-Za-z_][A-Za-z0-9_]*)$"},
        "additionalProperties": {"$ref": "#/$defs/Value"},
    },
}


def tidy(schema: Any) -> Any:
    """Return pydantic's JSON Schema in the form clients should see.

    - Drop the ``title`` pydantic gives every property.
    - Use ``anyOf`` for unions: pydantic writes ``oneOf`` for discriminated
      unions, which rejects a value that fits two options (e.g. ``int | float``).
    - Write constrained keys as ``propertyNames``: pydantic's
      ``patternProperties`` puts no constraint on keys that don't match.
    - Collapse the ``allOf: [{$ref}]`` wrappers of the hand-written definitions.
    - Leave ``null`` out of optional fields: a document leaves them out instead.
    """
    if isinstance(schema, list):
        return [tidy(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    options = schema.get("anyOf")
    if schema.get("default", 0) is None and options and {"type": "null"} in options:
        rest = [o for o in options if o != {"type": "null"}]
        schema = {k: v for k, v in schema.items() if k not in ("anyOf", "default")}
        schema |= rest[0] if len(rest) == 1 else {"anyOf": rest}
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key == "discriminator" and "oneOf" in schema:
            continue
        if key == "oneOf":
            key = "anyOf"
        if key == "allOf" and len(value) == 1 and set(value[0]) == {"$ref"}:
            result["$ref"] = value[0]["$ref"]
            continue
        if key == "patternProperties" and len(value) == 1:
            [(pattern, values)] = value.items()
            result["propertyNames"] = {"pattern": pattern}
            result["additionalProperties"] = tidy(values)
            continue
        result[key] = tidy(value)
    return result


def catalog_schema() -> dict[str, Any]:
    """Return the JSON Schema of the four catalog documents."""
    models: list[tuple[type[BaseModel], JsonSchemaMode]] = [
        (m, "validation") for m in (*_DOCUMENTS, *TYPE_MODELS)
    ]
    _, generated = models_json_schema(models, ref_template=_REF)
    defs = tidy(generated["$defs"])
    defs["TypeExpr"] = {
        "description": "A parameter, field or setpoint type, as a tree; 'kind' "
        "says which.",
        "oneOf": [{"$ref": _REF.format(model=m.__name__)} for m in TYPE_MODELS],
    }
    # Fields that default for Python construction, but every document must give.
    for document, keys in (
        (PlanCatalog, ["revision", "plans"]),
        (DeviceRegistry, ["revision", "devices"]),
        (RegistryDelta, []),
    ):
        definition = defs[document.__name__]
        required = ["schema_version", *keys, *definition.get("required", [])]
        definition["required"] = list(dict.fromkeys(required))
    defs |= _VALUE_DEFS
    roots = [{"$ref": _REF.format(model=d.__name__)} for d in _DOCUMENTS]
    return {
        "$schema": DIALECT,
        "$id": "https://github.com/jwlodek/bluesky-manifest/schemas/"
        "plan_device_catalog.schema.json",
        "title": "Bluesky plan and device catalog",
        "description": "What a client needs to know about the plans it may run "
        "and the devices it may pass them. Generated from the pydantic models in "
        f"bluesky_manifest.model; schema_version {SCHEMA_VERSION}.",
        "oneOf": roots,
        "$defs": {k: defs[k] for k in sorted(_referenced(roots, defs))},
    }


def _referenced(schema: Any, defs: dict[str, Any]) -> set[str]:
    """Return the names of the definitions ``schema`` refers to, at any depth."""
    found: set[str] = set()
    pending = [schema]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending += node
        elif isinstance(node, dict):
            ref = node.get("$ref", "")
            name = ref.removeprefix("#/$defs/")
            if ref.startswith("#/$defs/") and name not in found:
                found.add(name)
                pending.append(defs[name])
            pending += node.values()
    return found


def write_schema(path: str | Path = SCHEMA_PATH) -> None:
    """Write :func:`catalog_schema` to ``path``."""
    Path(path).write_text(json.dumps(catalog_schema(), indent=2) + "\n")


def main() -> None:
    """Write the schema to :data:`SCHEMA_PATH`."""
    write_schema()
    print(f"Wrote {SCHEMA_PATH}")
