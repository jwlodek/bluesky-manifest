"""Describe plans and devices for clients, in the plan and device catalog format.

See ``docs/plan_device_schema.md``. :mod:`~bluesky_manifest.generate` builds the
documents from a namespace, :mod:`~bluesky_manifest.model` has their pydantic
models (from which :mod:`~bluesky_manifest.schema` generates the JSON Schema),
:mod:`~bluesky_manifest.validate` checks plan calls, and
:mod:`~bluesky_manifest.namespace` finds the devices in a namespace.
"""

from bluesky_manifest.generate import (
    KNOWN_CYCLERS,
    KNOWN_PARAMETERS,
    Cycler,
    Doc,
    Excluding,
    Including,
    Inline,
    Label,
    Only,
    Units,
    WithSignals,
    datakey_type,
    describe_plan,
    device_registry,
    hint_mismatch,
    is_plan,
    plan_catalog,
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
    PlanCall,
    PlanCatalog,
    PlanDescription,
    RegistryDelta,
    TopLevelDevice,
    TypeExpr,
    Value,
    device_types,
    load_catalog,
    type_mismatch,
)
from bluesky_manifest.schema import SCHEMA_PATH, catalog_schema
from bluesky_manifest.validate import (
    call_model,
    call_schema,
    validate_call,
    value_schema,
)

try:
    from bluesky_manifest._version import __version__
except ImportError:  # pragma: no cover - not built/installed with hatch-vcs
    __version__ = "0.0.0+unknown"

__all__ = [
    "SCHEMA_PATH",
    "Value",
    "call_model",
    "call_schema",
    "catalog_schema",
    "__version__",
    "NO_DEFAULT",
    "SCHEMA_VERSION",
    "DeviceNode",
    "DeviceRegistry",
    "Parameter",
    "PlanCall",
    "PlanCatalog",
    "PlanDescription",
    "RegistryDelta",
    "TopLevelDevice",
    "TypeExpr",
    "Cycler",
    "Doc",
    "KNOWN_CYCLERS",
    "KNOWN_PARAMETERS",
    "Excluding",
    "Including",
    "Inline",
    "Label",
    "Only",
    "Units",
    "WithSignals",
    "datakey_type",
    "describe_plan",
    "device_registry",
    "device_types",
    "hint_mismatch",
    "is_plan",
    "load_catalog",
    "plan_catalog",
    "to_value",
    "type_mismatch",
    "type_expr",
    "validate_call",
    "value_schema",
    "write_catalog",
]
