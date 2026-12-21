import enum
from typing import Annotated, TypeVar

import bluesky.plan_stubs as bps
import pytest
from bluesky.protocols import Location, Movable, Readable
from ophyd_async.core import (
    AsyncStatus,
    StrictEnum,
    soft_signal_r_and_setter,
    soft_signal_rw,
)
from pydantic import ValidationError

from bluesky_manifest import (
    Cycler,
    DeviceRegistry,
    PlanCatalog,
    call_model,
    describe_plan,
    type_expr,
    validate_call,
)
from bluesky_manifest._generics import type_arguments
from bluesky_manifest.model import same_type, type_fits

_MOVABLE = "bluesky.protocols.Movable"


class Mode(enum.Enum):
    A = "A"
    B = "B"


class Dial:
    """Implements Movable[str] and Locatable[str] without subclassing them."""

    def set(self, value: str) -> AsyncStatus: ...

    async def locate(self) -> Location[str]: ...


def test_protocol_arguments_come_from_method_signatures():
    found = {g.__name__: args for g, args in type_arguments(Dial()).items()}
    assert found["Movable"] == (str,)
    assert found["Locatable"] == (str,)


class Gain(StrictEnum):
    LOW = "Low"
    HIGH = "High"


def test_signal_arguments_come_from_its_datatype():
    found = {
        g.__name__: args for g, args in type_arguments(soft_signal_rw(Gain)).items()
    }
    for name in ("Movable", "Locatable", "Readable", "Subscribable"):
        assert found[name] == (Gain,)
    read_only = type_arguments(soft_signal_r_and_setter(int)[0])
    assert read_only[Readable] == (int,)
    assert Movable not in read_only


def set_value[T](dev: Movable[T], value: T, others: list[T] | None = None):
    yield from bps.null()


def copy[T](src: Readable[T], dst: Movable[T]):
    yield from bps.null()


def same[T: (int, float, Mode)](x: T, y: T, z: list[T]):
    yield from bps.null()


def numeric[T: (int, float)](dev: Movable[T], value: T):
    yield from bps.null()


def fixed(dev: Movable[float]):
    yield from bps.null()


def move[F: float](*args: Annotated[Movable | float, Cycler(Movable[F], F)]):
    yield from bps.null()


def test_typevars_are_declared_and_used_by_name():
    plan = describe_plan("set_value", set_value, {})
    assert plan["type_variables"] == {"T": {}}
    dev, value, others = (p["type"] for p in plan["parameters"])
    use = {"kind": "type_variable", "name": "T"}
    assert dev["arguments"] == {_MOVABLE: [use]}
    assert value == use
    assert others["of"]["items"] == use
    assert describe_plan("same", same, {})["type_variables"]["T"]["options"] == [
        {"kind": "integer"},
        {"kind": "number"},
        type_expr(Mode),
    ]
    assert describe_plan("fixed", fixed, {})["parameters"][0]["type"]["arguments"] == {
        _MOVABLE: [{"kind": "number"}]
    }
    # Only used in a cycler's items: solved per group.
    assert describe_plan("move", move, {})["type_variables"] == {
        "F": {"bound": {"kind": "number"}, "per_group": True}
    }
    assert type_expr(TypeVar("U")) == {"kind": "type_variable", "name": "U"}


def _node(argument=None):
    node = {"classes": ["x.Device"], "protocols": ["Movable", "Readable"]}
    if argument is not None:
        node["type_arguments"] = {
            _MOVABLE: [argument],
            "bluesky.protocols.Readable": [argument],
        }
    return node


_MODE = {"kind": "enum", "name": "x.Mode", "choices": [{"value": "A"}]}


@pytest.fixture
def registry():
    return DeviceRegistry.model_validate(
        {
            "devices": {
                "motor": _node({"kind": "number"}),
                "counter": _node({"kind": "integer"}),
                "mode": _node(_MODE),
                "unknown": _node(),
            }
        }
    )


@pytest.fixture
def catalog():
    plans = (set_value, copy, same, numeric, fixed, move)
    return PlanCatalog.from_namespace({"mv": bps.mv, **{p.__name__: p for p in plans}})


def _device(path):
    return {"$device": path}


def _call(plan, *args, **kwargs):
    return {"plan": plan, "args": list(args), "kwargs": kwargs}


@pytest.mark.parametrize(
    ("call", "errors"),
    [
        (_call("set_value", _device("mode"), "A"), []),
        (_call("set_value", _device("mode"), "B"), ["value: 'B' is not 'A'"]),
        (
            _call("set_value", _device("motor"), 1, others=[2, "x"]),
            ["others[1]: 'x' is not of type 'number'"],
        ),
        # A device whose argument isn't known binds nothing: anything goes.
        (_call("set_value", _device("unknown"), {"a": 1}), []),
        (_call("copy", _device("motor"), _device("motor")), []),
        (
            _call("copy", _device("motor"), _device("mode")),
            ["dst: 'mode' takes Mode, but 'motor' (src) takes number"],
        ),
        (_call("same", 1, 2.5, [3]), []),
        (_call("same", "A", "A", ["A"]), []),
        (
            _call("same", 1, 2.5, ["A"]),
            [
                "x, y, z: must all be the same one of integer, number or Mode "
                "(got 1, 2.5, 'A')"
            ],
        ),
        (
            _call("numeric", _device("mode"), "A"),
            ["dev: 'mode' takes Mode, not allowed here"],
        ),
        (
            _call("numeric", _device("counter"), 2.5),
            ["value: 2.5 is not of type 'integer'"],
        ),
        (_call("fixed", _device("counter")), ["dev.$device: 'counter' is not"]),
        # Each group of mv's *args has its own T.
        (_call("mv", _device("motor"), 1.5, _device("mode"), "A"), []),
        (
            _call("mv", _device("motor"), "x", _device("mode"), 3),
            ["args[1]: 'x' is not of type 'number'", "args[3]: 3 is not 'A'"],
        ),
        # The bound applies when the device's argument isn't known.
        (
            _call("move", _device("unknown"), "far"),
            ["args[1]: 'far' is not of type 'number'"],
        ),
    ],
)
def test_calls_solve_their_type_variables(catalog, registry, call, errors):
    found = validate_call(catalog, call, registry)
    assert len(found) == len(errors), found
    assert all(f.startswith(e) for f, e in zip(found, errors, strict=True)), found


def test_shared_options_are_checked_without_a_registry(catalog):
    assert validate_call(catalog, _call("same", 1, 2.5, ["A"]))


def test_call_models_solve_type_variables_too(catalog, registry):
    model = call_model(catalog["set_value"], registry)
    assert model.model_validate({"dev": _device("mode"), "value": "A"}).value == "A"
    with pytest.raises(ValidationError):
        model.model_validate({"dev": _device("mode"), "value": "B"})
    with pytest.raises(ValidationError, match="must all be the same"):
        call_model(catalog["same"]).model_validate({"x": 1, "y": "A", "z": []})


def test_device_choices_follow_declarations_and_bindings(catalog, registry):
    copy_plan = catalog["copy"]
    dst = copy_plan.parameter("dst").type
    assert registry.find(dst, copy_plan.type_variables, {"T": _MODE}) == [
        "mode",
        "unknown",
    ]
    numeric_plan = catalog["numeric"]
    assert registry.find(
        numeric_plan.parameter("dev").type, numeric_plan.type_variables
    ) == ["motor", "counter", "unknown"]


def test_type_variables_must_be_declared():
    entry = describe_plan("set_value", set_value, {})
    del entry["type_variables"]
    with pytest.raises(ValidationError, match="undeclared"):
        PlanCatalog.model_validate({"plans": {"s": entry}})


@pytest.mark.parametrize(
    ("source", "target", "fits"),
    [
        ({"kind": "integer"}, {"kind": "number"}, True),
        ({"kind": "number"}, {"kind": "integer"}, False),
        ({"kind": "integer"}, {"kind": "optional", "of": {"kind": "number"}}, True),
        ({"kind": "literal", "values": ["A"]}, _MODE, True),
        (_MODE, {"kind": "string"}, False),
    ],
)
def test_type_fits(source, target, fits):
    assert type_fits(source, target) is fits
    assert same_type(source, source)
