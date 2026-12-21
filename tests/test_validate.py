import dataclasses
import enum
import re
from typing import Annotated, Literal

import bluesky.plan_stubs as bps
import jsonschema
import numpy as np
import pytest
from annotated_types import Gt, Le, MaxLen, MinLen
from bluesky.protocols import Movable, Readable
from pydantic import ValidationError

from bluesky_manifest import (
    DeviceRegistry,
    PlanCatalog,
    call_schema,
    plan_catalog,
    validate_call,
    value_schema,
)


class Mode(enum.Enum):
    FAST = "Fast"
    SLOW = "Slow"


@dataclasses.dataclass
class Setup:
    motor: Movable
    exposure: Annotated[float, Gt(0)] = 0.1


def scan(
    detectors: Annotated[list[Readable], MinLen(1)],
    positions: Annotated[list[Annotated[float, Le(10)]], MinLen(2)],
    *,
    mode: Mode = Mode.FAST,
    sample: Annotated[str, re.compile(r"^[A-Z]{2}[0-9]+$")] | None = None,
    setup: Setup | None = None,
    tags: Annotated[dict[str, str], MaxLen(2)] | None = None,
):
    """Scan."""
    yield from bps.null()


_SETUP = f"{__name__}.Setup"


@pytest.fixture
def catalog() -> PlanCatalog:
    return PlanCatalog.from_dict(plan_catalog({"scan": scan}))


@pytest.fixture
def registry() -> DeviceRegistry:
    def node(*protocols, signal=False):
        return {"classes": ["x.Device"], "protocols": list(protocols), "signal": signal}

    return DeviceRegistry.from_dict(
        {
            "schema_version": 1,
            "revision": 0,
            "devices": {
                "det": node("Readable"),
                "motor": node("Movable", "Readable"),
                "temperature": node("Readable", signal=True),
            },
        }
    )


def _call(*args, **kwargs):
    return {"plan": "scan", "args": list(args), "kwargs": kwargs}


_VALID = [
    _call([{"$device": "det"}], [0, 1.5]),
    _call(detectors=[{"$device": "det"}], positions=[0, 10]),
    _call(
        [{"$device": "det"}, {"$device": "motor"}],
        [0, 1],
        mode="Slow",
        sample="AB12",
        setup={"$record": _SETUP, "motor": {"$device": "motor"}},
    ),
]

_INVALID = [
    (_call([], [0, 1]), "detectors: [] should be non-empty"),
    (_call([{"$device": "det"}], [0, 11]), "positions[1]: 11 is greater than"),
    (
        _call([{"$device": "det"}], [0, 1], mode="Medium"),
        "mode: 'Medium' is not 'Fast' or 'Slow'",
    ),
    (_call([{"$device": "det"}], [0, 1], sample="ab12"), "sample: 'ab12' does not"),
    (
        _call([{"$device": "det"}], [0, 1], setup={"$record": _SETUP}),
        "setup.motor: missing required field",
    ),
    (
        _call(
            [{"$device": "det"}],
            [0, 1],
            setup={"$record": _SETUP, "motor": {"$device": "det"}},
        ),
        "setup.motor.$device: 'det' is not 'motor'",
    ),
    (_call([{"$device": "temperature"}], [0, 1]), "detectors[0].$device: 'tempera"),
    (
        _call([{"$device": "det"}], [0, 1], setup={"motor": {"$device": "motor"}}),
        f"setup: expected a {_SETUP} record, got a plain object (no '$record')",
    ),
    (
        _call(
            [{"$device": "det"}],
            [0, 1],
            setup={"$record": "other.Setup", "motor": {"$device": "motor"}},
        ),
        f"setup: expected a {_SETUP} record, not 'other.Setup'",
    ),
    (_call([{"$device": "det"}]), "positions: missing required argument"),
    (
        _call([{"$device": "det"}], [0, 1], positions=[0, 1]),
        "positions: given by position and by keyword",
    ),
    (_call([{"$device": "det"}], [0, 1], [2]), "scan takes 2 positional arguments"),
    (_call([{"$device": "det"}], [0, 1], speed=1), "speed: unexpected argument"),
    ({"plan": "nope"}, "unknown plan 'nope'"),
    (
        _call([{"$device": "det"}], [0, 1], sample=3),
        "sample: 3 is not of type 'null' or 'string'",
    ),
    (
        _call([{"$device": "det"}], [0, 1], tags={"a": "x", "b": "y", "c": "z"}),
        "tags: {'a': 'x', 'b': 'y', 'c': 'z'} has more than 2 items",
    ),
]


@pytest.mark.parametrize("call", _VALID)
def test_valid_calls_pass(catalog, registry, call):
    assert validate_call(catalog, call, registry) == []
    jsonschema.validate(call, call_schema(catalog["scan"], registry))


@pytest.mark.parametrize("call, message", _INVALID)
def test_invalid_calls_are_reported_by_argument(catalog, registry, call, message):
    errors = validate_call(catalog, call, registry)
    assert any(e.startswith(message) for e in errors), errors
    if call["plan"] == "scan":
        # The schema alone, as a non-Python client would use it, agrees.
        validator = jsonschema.Draft202012Validator(
            call_schema(catalog["scan"], registry)
        )
        assert not validator.is_valid(call)


def test_every_error_in_an_optional_value_is_reported(catalog):
    call = _call([{"$device": "det"}], [0, 1], tags={"a": 1, "$b": "x"})
    assert validate_call(catalog, call) == [
        "tags.a: 1 is not of type 'string'",
        "tags: key '$b' may not start with '$'",
    ]


def test_python_clients_validate_arguments_with_the_call_model(catalog, registry):
    model = catalog["scan"].call_model(registry)
    arguments = model.model_validate(
        {"detectors": [{"$device": "det"}], "positions": [0, 1], "mode": "Slow"}
    )
    assert arguments.mode == "Slow"
    assert arguments.positions == [0, 1]
    with pytest.raises(ValidationError) as raised:
        # Strict, as JSON: a string is not a number.
        model.model_validate({"detectors": [{"$device": "det"}], "positions": ["0"]})
    [error] = raised.value.errors()
    assert error["loc"] == ("positions", 0)


def test_without_a_registry_any_well_formed_device_path_is_accepted(catalog):
    assert validate_call(catalog, _call([{"$device": "anything.x[1]"}], [0, 1])) == []
    [error] = validate_call(catalog, _call([{"$device": "1bad"}], [0, 1]))
    assert error.startswith("detectors[0].$device: '1bad' does not match")


def test_value_schema_translates_constraints():
    assert value_schema(
        {"kind": "mapping", "values": {"kind": "integer", "step": 2}, "max_items": 3}
    ) == {
        "type": "object",
        "propertyNames": {"pattern": "^[^$]"},
        "additionalProperties": {"type": "integer", "multipleOf": 2},
        "maxProperties": 3,
    }
    # Float steps aren't checked: 0.3 is not a binary multiple of 0.1.
    assert value_schema({"kind": "number", "step": 0.1}) == {"type": "number"}


def load_pattern(
    pattern: np.ndarray[tuple[Literal[2], int], np.dtype[np.float64]],
):
    yield from bps.null()


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ([[0, 1.5], [2, 3]], None),
        ([[0, 1.5]], "pattern: [[0, 1.5]] has fewer than 2 items"),
        ([[0, 1], [2, "x"]], "pattern[1][1]: 'x' is not of type 'number'"),
        ([[0, 1], 2], "pattern[1]: 2 is not of type 'array'"),
    ],
)
def test_arrays_are_nested_lists_of_their_shape(value, message):
    catalog = PlanCatalog.from_dict(plan_catalog({"load_pattern": load_pattern}))
    call = {"plan": "load_pattern", "args": [value], "kwargs": {}}
    errors = validate_call(catalog, call)
    assert errors == ([] if message is None else [message])
    schema = jsonschema.Draft202012Validator(call_schema(catalog["load_pattern"]))
    assert schema.is_valid(call) is (message is None)
