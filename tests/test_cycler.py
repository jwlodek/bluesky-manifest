from typing import Annotated, Any

import bluesky.plan_stubs as bps
import bluesky.plans as bp
import jsonschema
import pytest
from bluesky.protocols import Movable

from bluesky_manifest import (
    Cycler,
    DeviceRegistry,
    Doc,
    Label,
    PlanCatalog,
    Units,
    WithSignals,
    call_schema,
    describe_plan,
    plan_catalog,
    type_expr,
    type_mismatch,
    validate_call,
)


def move(
    *pairs: Annotated[
        Movable | float,
        Cycler(
            Movable,
            Annotated[float, Units("mm"), Doc("Where to move it."), Label("Position")],
        ),
    ],
    settle: float = 0,
):
    """Move pairs of motor and position."""
    yield from bps.null()


def bad_nested(things: list[Annotated[Movable | float, Cycler(Movable, float)]]):
    yield from bps.null()


def bad_item(*args: Annotated[Movable | float, Cycler(Movable, str)]):
    yield from bps.null()


def _device(path):
    return {"$device": path}


@pytest.fixture
def registry():
    return DeviceRegistry.model_validate(
        {
            "devices": {
                "m": {"classes": ["x.Motor"], "protocols": ["Movable", "Readable"]},
                "det": {"classes": ["x.Detector"], "protocols": ["Readable"]},
            }
        }
    )


@pytest.fixture
def catalog():
    return PlanCatalog.from_namespace(
        {"move": move, "scan": bp.scan, "mv": bps.mv, "grid_scan": bp.grid_scan}
    )


def test_cycler_describes_the_groups_of_args():
    [pairs, _] = describe_plan("move", move, {})["parameters"]
    assert pairs["kind"] == "var_positional"
    assert pairs["required"] is True
    assert pairs["type"] == {
        "kind": "cycler",
        "items": [
            # Unlabelled: a form labels it by its type.
            {"type": {"kind": "device", "protocols": ["Movable"]}},
            {
                "type": {"kind": "number", "units": "mm"},
                "description": "Where to move it.",
                "ui": {"label": "Position"},
            },
        ],
        "min_groups": 1,
    }


def test_bluesky_plans_get_their_cyclers_without_annotations(catalog):
    def args(plan):
        return catalog[plan].parameter("args").type.to_dict()

    def kinds(plan):
        return [i["type"]["kind"] for i in args(plan)["items"]]

    def labels(plan):
        return [i["ui"]["label"] for i in args(plan)["items"]]

    assert kinds("scan") == ["device", "number", "number"]
    assert labels("scan") == ["Motor", "Start", "Stop"]
    # mv's values are whatever each group's device's set() takes.
    mover, value = (i["type"] for i in args("mv")["items"])
    assert mover["arguments"] == {
        "bluesky.protocols.Movable": [{"kind": "type_variable", "name": "T"}]
    }
    assert value == {"kind": "type_variable", "name": "T"}
    assert catalog["mv"].type_variables["T"].per_group
    assert catalog["mv"].gui_supported
    # bluesky moves signals too.
    assert args("scan")["items"][0]["type"] == {
        "kind": "device",
        "protocols": ["Movable"],
        "signals": True,
    }
    # Grid scans in the current form; snaking is set by snake_axes.
    assert kinds("grid_scan") == ["device", "number", "number", "integer"]
    assert labels("grid_scan") == ["Motor", "Start", "Stop", "Num"]
    assert labels("mv") == ["Device", "Value"]
    # num=None is only for the old form with num last in *args.
    num = catalog["scan"].parameter("num")
    assert num.required and not num.has_default
    assert num.type.to_dict() == {"kind": "integer", "minimum": 1}


@pytest.mark.parametrize(
    ("args", "errors"),
    [
        ([_device("m"), 1.5], []),
        ([_device("m"), 1, _device("m"), 2], []),
        ([_device("m")], ["pairs: 1 arguments don't make whole groups of 2"]),
        ([], ["pairs: needs at least 1 group(s) of (device, Position)"]),
        (
            [_device("m"), 1, _device("det"), "x"],
            ["pairs[2].$device: 'det'", "pairs[3]:"],
        ),
    ],
)
def test_calls_are_checked_group_by_group(catalog, registry, args, errors):
    call = {"plan": "move", "args": args}
    found = validate_call(catalog, call, registry)
    assert len(found) == len(errors)
    assert all(f.startswith(e) for f, e in zip(found, errors, strict=True)), found
    schema = jsonschema.Draft202012Validator(call_schema(catalog["move"], registry))
    if not errors:
        assert schema.is_valid(call)


def test_type_mismatch_checks_flat_args(catalog):
    expr = catalog["move"].parameter("pairs").type
    assert type_mismatch(expr, ["m", 1.0]) is None
    assert "groups of 2" in (type_mismatch(expr, ["m"]) or "")
    assert type_mismatch(expr, ["m", "far"]) is not None


def test_misused_cyclers_leave_the_plan_out(caplog):
    document = plan_catalog({"bad_nested": bad_nested, "bad_item": bad_item})
    assert document["plans"] == {}
    assert "only for *args" in caplog.text or "nested" in caplog.text
    assert "doesn't fit the hint" in caplog.text


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"min_groups": -1},
        {"min_groups": 2, "max_groups": 1},
    ],
)
def test_cycler_arguments_are_checked(kwargs):
    with pytest.raises(TypeError):
        Cycler(*([] if not kwargs else [Movable]), **kwargs)


def test_a_cycler_type_is_only_for_var_positional_parameters():
    with pytest.raises(ValueError, match="var_positional"):
        PlanCatalog.model_validate(
            {
                "plans": {
                    "p": {
                        "name": "p",
                        "parameters": [
                            {
                                "name": "a",
                                "kind": "positional_or_keyword",
                                "required": True,
                                "type": type_expr(Annotated[Any, Cycler(Any)]),
                            }
                        ],
                    }
                }
            }
        )


def test_with_signals_lets_a_device_parameter_take_signals(registry):
    registry = registry.model_copy(
        update={
            "devices": {
                **registry.devices,
                **DeviceRegistry.model_validate(
                    {
                        "devices": {
                            "gain": {
                                "classes": ["x.Signal"],
                                "protocols": ["Movable", "Readable"],
                                "signal": True,
                            }
                        }
                    }
                ).devices,
            }
        }
    )
    assert registry.find(type_expr(Movable)) == ["m"]
    expr = type_expr(Annotated[Movable | None, WithSignals()])
    assert expr["of"]["signals"] is True
    assert registry.find(expr["of"]) == ["m", "gain"]
    with pytest.raises(TypeError, match="WithSignals only applies"):
        type_expr(Annotated[float, WithSignals()])
