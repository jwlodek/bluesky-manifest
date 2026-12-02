"""Describe plans and devices for clients, in the plan and device catalog format.

See ``docs/plan_device_schema.md``. :mod:`~bluesky_manifest.generate` builds the
documents from a namespace, :mod:`~bluesky_manifest.model` gives typed views of
them with lookups, and :mod:`~bluesky_manifest.namespace` finds the devices in a
namespace.
"""

from pathlib import Path

from bluesky_manifest.generate import (
    Units,
    describe_plan,
    device_registry,
    is_plan,
    plan_catalog,
    set_type,
    to_value,
    type_expr,
    write_catalog,
)
from bluesky_manifest.model import (
    NO_DEFAULT,
    SCHEMA_VERSION,
    DeviceNode,
    DeviceRegistry,
    Parameter,
    PlanCatalog,
    PlanDescription,
    Value,
    device_types,
    load_catalog,
)
from bluesky_manifest.validate import call_schema, validate_call, value_schema

try:
    from bluesky_manifest._version import __version__
except ImportError:  # pragma: no cover - not built/installed with hatch-vcs
    __version__ = "0.0.0+unknown"

#: The JSON Schema (draft 2020-12) for the catalog documents.
SCHEMA_PATH = Path(__file__).parent / "schemas" / "plan_device_catalog.schema.json"

__all__ = [
    "SCHEMA_PATH",
    "Value",
    "call_schema",
    "__version__",
    "NO_DEFAULT",
    "SCHEMA_VERSION",
    "DeviceNode",
    "DeviceRegistry",
    "Parameter",
    "PlanCatalog",
    "PlanDescription",
    "Units",
    "describe_plan",
    "device_registry",
    "device_types",
    "is_plan",
    "load_catalog",
    "plan_catalog",
    "set_type",
    "to_value",
    "type_expr",
    "validate_call",
    "value_schema",
    "write_catalog",
]
