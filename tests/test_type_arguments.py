from typing import Annotated, TypeVar

import bluesky.plan_stubs as bps
import pytest
from bluesky.protocols import Location, Movable
from ophyd_async.core import AsyncStatus
from pydantic import ValidationError

from bluesky_manifest import (
    Cycler,
    DeviceRegistry,
    PlanCatalog,
    call_model,
    describe_plan,
    hint_mismatch,
    type_expr,
    validate_call,
)
from bluesky_manifest._generics import type_arguments

T = TypeVar("T")
_MOVABLE = "bluesky.protocols.Movable"


class Dial:
    """Implements Movable[str] and Locatable[str] without subclassing them."""

    def set(self, value: str) -> AsyncStatus: ...

    async def locate(self) -> Location[str]: ...


def test_protocol_arguments_come_from_method_signatures():
    found = {g.__name__: args for g, args in type_arguments(Dial()).items()}
    assert found["Movable"] == (str,)
    assert found["Locatable"] == (str,)


def set_value[T, F: float](
    dev: Movable[T], value: T, others: list[T] | None = None, gain: F = 1.0
):
    yield from bps.null()


def move[F: float](*args: Annotated[Movable | float, Cycler(Movable[F], F)]):
    yield from bps.null()


def test_typevars_refer_to_the_device_that_binds_them():
    types = {
        p["name"]: p["type"] for p in describe_plan("s", set_value, {})["parameters"]
    }
    ref = {"kind": "type_argument", "generic": _MOVABLE, "index": 0, "parameter": "dev"}
    assert types["value"] == ref
    assert types["others"]["of"]["items"] == ref
    # Not bound by a device: its bound.
    assert types["gain"] == {"kind": "number"}
    [args] = describe_plan("m", move, {})["parameters"]
    assert args["type"]["items"][1] == {
        "kind": "type_argument",
        "generic": _MOVABLE,
        "index": 0,
        "item": 0,
        "fallback": {"kind": "number"},
    }


def _node(argument=None):
    node = {"classes": ["x.Device"], "protocols": ["Movable"]}
    if argument is not None:
        node["type_arguments"] = {_MOVABLE: [argument]}
    return node


@pytest.fixture
def registry():
    mode = {"kind": "enum", "name": "x.Mode", "choices": [{"value": "A"}]}
    return DeviceRegistry.model_validate(
        {
            "devices": {
                "motor": _node({"kind": "number"}),
                "mode": _node(mode),
                "unknown": _node(),
            }
        }
    )


@pytest.fixture
def catalog():
    return PlanCatalog.from_namespace(
        {"set_value": set_value, "move": move, "mv": bps.mv}
    )


def _device(path):
    return {"$device": path}


@pytest.mark.parametrize(
    ("call", "errors"),
    [
        ({"plan": "set_value", "args": [_device("mode"), "A"]}, []),
        (
            {"plan": "set_value", "args": [_device("mode"), "B"]},
            ["value: 'B' is not 'A'"],
        ),
        (
            {
                "plan": "set_value",
                "args": [_device("motor"), 1],
                "kwargs": {"others": [2, "x"]},
            },
            ["others[1]: 'x' is not of type 'number'"],
        ),
        # Unknown argument and no fallback: anything goes.
        ({"plan": "set_value", "args": [_device("unknown"), {"a": 1}]}, []),
        # Each group of mv's *args follows its own device.
        (
            {"plan": "mv", "args": [_device("motor"), 1, _device("mode"), 3]},
            ["args[3]: 3 is not 'A'"],
        ),
        # The fallback (F's bound) applies when the device's argument is unknown.
        (
            {"plan": "move", "args": [_device("unknown"), "far"]},
            ["args[1]: 'far' is not of type 'number'"],
        ),
    ],
)
def test_calls_are_checked_against_the_chosen_devices(catalog, registry, call, errors):
    assert validate_call(catalog, call, registry) == errors


def test_call_models_resolve_references_too(catalog, registry):
    model = call_model(catalog["set_value"], registry)
    assert model.model_validate({"dev": _device("mode"), "value": "A"}).value == "A"
    with pytest.raises(ValidationError):
        model.model_validate({"dev": _device("mode"), "value": "B"})


def test_references_must_name_devices():
    entry = describe_plan("s", set_value, {})
    entry["parameters"][0]["type"] = {"kind": "number"}
    with pytest.raises(ValidationError, match="not a device"):
        PlanCatalog.model_validate({"plans": {"s": entry}})


def test_hint_mismatch_uses_the_fallback():
    [args] = describe_plan("m", move, {})["parameters"]
    assert hint_mismatch(float, args["type"]["items"][1]) is None
    assert hint_mismatch(str, args["type"]["items"][1]) is not None
    assert type_expr(T) == {"kind": "any", "python": "T"}
