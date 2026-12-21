import dataclasses
import enum
import functools
import json
import re
import sys
import types
from collections.abc import Sequence
from typing import Annotated, Any, Literal

import bluesky.plan_stubs as bps
import numpy as np
import ophyd
import pytest
import yaml
from annotated_types import Ge, Gt, MaxLen, MinLen, doc
from bluesky.protocols import Movable, Readable
from ophyd_async.core import (
    Array1D,
    Device,
    DeviceVector,
    StandardReadable,
    init_devices,
    soft_signal_rw,
)
from ophyd_async.sim import SimMotor, SimPointDetector

from bluesky_manifest import (
    SCHEMA_PATH,
    Doc,
    Excluding,
    Label,
    Units,
    datakey_type,
    describe_plan,
    device_registry,
    hint_mismatch,
    plan_catalog,
    to_value,
    type_expr,
    write_catalog,
)
from bluesky_manifest._names import qualified_name

jsonschema = pytest.importorskip("jsonschema")

_SCHEMA = json.loads(SCHEMA_PATH.read_text())


class Slits(StandardReadable):
    """Slits with a horizontal and vertical gap."""

    def __init__(self, name: str = ""):
        with self.add_children_as_readables():
            self.horizontal_gap = soft_signal_rw(float, units="mm")
            self.vertical_gap = soft_signal_rw(float, units="mm")
        super().__init__(name=name)


def _assert_valid(document: dict[str, Any]):
    validator = jsonschema.Draft202012Validator(_SCHEMA)
    errors = [
        f"{list(e.absolute_path)}: {e.message}" for e in validator.iter_errors(document)
    ]
    assert not errors, errors[:5]


class Mode(enum.Enum):
    FAST = "Fast"
    SLOW = "Slow"


@dataclasses.dataclass(frozen=True)
class ScanPoint:
    """Where to measure, and with what.

    Attributes
    ----------
    stage : Movable
        The stage to move.
    """

    stage: Movable
    detectors: Sequence[Readable]
    exposure: Annotated[float, Units("s"), Gt(0)] = 0.1


def scan(
    points: list[ScanPoint],
    mode: Mode = Mode.FAST,
    step: Annotated[float, Units("mm"), Ge(0)] = 1.0,
    repeats: int = 1,
    note: str | None = None,
    stage: SimMotor | Slits | None = None,
):
    """Scan some points.

    Parameters
    ----------
    points : list[ScanPoint]
        The points, in order.
    """
    yield from bps.null()


def opaque(thing: Any):
    """Take something no form can build."""
    yield from bps.null()


def google_style(count: int):
    """Count in Google style.

    Args:
        count (int): How many to count.
    """
    yield from bps.null()


def rest_style(count: int):
    """Count in reST style.

    :param count: How many to count.
    """
    yield from bps.null()


@dataclasses.dataclass
class Documented:
    """Fields documented through ``Doc``."""

    gap: Annotated[float, Doc("The gap width.")] = dataclasses.field(
        default=1.0, metadata={"description": "Ignored: Doc wins."}
    )


def documented(
    sample: Annotated[str, Doc("Sample name.")],
    setup: Documented,
    count: Annotated[int, Doc("How many to count.")] = 1,
    note: Annotated[str, doc("A note.")] | None = None,
):
    """Use descriptions from ``Annotated`` metadata.

    Parameters
    ----------
    count : int
        Ignored: Doc wins.
    """
    yield from bps.null()


def test_annotated_doc_takes_precedence_over_other_descriptions():
    catalog = plan_catalog({"documented": documented})
    params = {p["name"]: p for p in catalog["plans"]["documented"]["parameters"]}
    assert params["sample"]["description"] == "Sample name."
    assert params["count"]["description"] == "How many to count."
    assert params["note"]["description"] == "A note."
    [gap] = params["setup"]["type"]["fields"]
    assert gap["description"] == "The gap width."


@pytest.mark.parametrize("plan", [google_style, rest_style])
def test_plan_catalog_reads_parameter_descriptions_in_other_styles(plan):
    catalog = plan_catalog({plan.__name__: plan})
    [param] = catalog["plans"][plan.__name__]["parameters"]
    assert param["description"] == "How many to count."


class _Axes(Device):
    def __init__(self, name=""):
        self.axis = DeviceVector({1: SimMotor()})
        super().__init__(name=name)


@pytest.fixture
def namespace(RE):
    with init_devices(mock=True):
        motor = SimMotor(name="motor")
        slits = Slits(name="a_slits")
        axes = _Axes(name="axes")
    return {
        "motor": motor,
        "m": motor,
        "a_slits": slits,
        "axes": axes,
        "temperature": soft_signal_rw(float, 1.5, units="degC", name="temperature"),
        "scan": scan,
        "opaque": opaque,
        "not_a_plan": print,
        "_hidden": scan,
    }


def test_plan_catalog_describes_types_defaults_and_records(namespace):
    catalog = plan_catalog(namespace, revision=3)
    _assert_valid(catalog)
    assert list(catalog["plans"]) == ["opaque", "scan"]
    plan = catalog["plans"]["scan"]
    assert plan["description"] == "Scan some points."
    params = {p["name"]: p for p in plan["parameters"]}
    points = params["points"]
    assert points["required"] is True
    assert points["description"] == "The points, in order."
    record = points["type"]["items"]
    assert points["type"]["kind"] == "sequence"
    assert record["kind"] == "record"
    assert record["name"].endswith("test_generate.ScanPoint")
    fields = {f["name"]: f for f in record["fields"]}
    assert fields["stage"]["type"] == {"kind": "device", "protocols": ["Movable"]}
    assert fields["stage"]["description"] == "The stage to move."
    assert fields["detectors"]["type"]["items"] == {
        "kind": "device",
        "protocols": ["Readable"],
    }
    assert fields["exposure"] == {
        "name": "exposure",
        "type": {"kind": "number", "units": "s", "exclusive_minimum": 0},
        "required": False,
        "default": 0.1,
    }
    assert params["mode"]["type"]["choices"] == [{"value": "Fast"}, {"value": "Slow"}]
    assert params["mode"]["default"] == "Fast"
    assert params["step"]["type"] == {"kind": "number", "units": "mm", "minimum": 0}
    assert params["note"]["type"] == {"kind": "optional", "of": {"kind": "string"}}
    stage = params["stage"]["type"]
    assert stage["kind"] == "optional"
    assert stage["of"]["kind"] == "device"
    assert [c.rsplit(".", 1)[1] for c in stage["of"]["classes"]] == [
        "SimMotor",
        "Slits",
    ]
    assert "gui_supported" not in plan
    assert catalog["plans"]["opaque"]["gui_supported"] is False


def test_device_registry_describes_the_tree(namespace):
    registry = device_registry(namespace, revision=7)
    _assert_valid(registry)
    devices = registry["devices"]
    assert list(devices) == ["a_slits", "axes", "motor", "temperature"]
    motor = devices["motor"]
    assert motor["aliases"] == ["m"]
    assert motor["connected"] is True
    assert motor["classes"] == [
        "ophyd_async.sim.SimMotor",
        "ophyd_async.core.StandardReadable",
        "ophyd_async.core.StandardMovable",
        "ophyd_async.core.StandardFlyable",
        "ophyd_async.core.Device",
    ]
    assert {"Movable", "Readable", "Locatable", "Stoppable"} <= set(motor["protocols"])
    # From StandardMovable[float], through Locatable to Movable.
    assert motor["type_arguments"]["bluesky.protocols.Movable"] == [{"kind": "number"}]
    # A soft signal's type is set when it's made, so it comes from its datatype.
    temperature = devices["temperature"]["type_arguments"]
    assert temperature["bluesky.protocols.Movable"] == [{"kind": "number"}]
    readback = motor["children"]["user_readback"]
    assert readback["signal"] is True
    assert readback["access"] == "r"
    assert readback["read_format"] == "hinted"
    children = motor["children"]
    assert children["velocity"]["read_format"] == "config"
    assert children["user_setpoint"]["read_format"] == "none"
    assert readback["datakey"]["dtype"] == "number"
    assert devices["axes"]["children"]["axis"]["index"] == "int"
    assert "1" in devices["axes"]["children"]["axis"]["children"]
    temperature = devices["temperature"]
    assert temperature["access"] == "rw"
    assert temperature["datakey"]["units"] == "degC"


def test_partial_plans_are_described_by_their_function_without_bound_args(namespace):
    namespace["fast_scan"] = functools.partial(scan, [], mode=Mode.SLOW)
    catalog = plan_catalog(namespace)
    _assert_valid(catalog)
    plan = catalog["plans"]["fast_scan"]
    assert plan["module"] == __name__
    assert plan["description"] == "Scan some points."
    names = [p["name"] for p in plan["parameters"]]
    assert names == ["step", "repeats", "note", "stage"]
    step = plan["parameters"][0]
    assert step["type"] == {"kind": "number", "units": "mm", "minimum": 0}


def test_values_tag_devices_and_records(namespace):
    paths = {id(namespace["motor"]): "motor"}
    point = ScanPoint(namespace["motor"], [namespace["motor"]])
    assert to_value(point, paths) == {
        "$record": f"{__name__}.ScanPoint",
        "stage": {"$device": "motor"},
        "detectors": [{"$device": "motor"}],
        "exposure": 0.1,
    }
    for bad in (object(), float("nan"), {"$x": 1}, namespace["a_slits"]):
        with pytest.raises(ValueError):
            to_value(bad, paths)


@pytest.mark.parametrize(
    "hint, expected",
    [
        (
            tuple[int, str],
            {"kind": "tuple", "items": [{"kind": "integer"}, {"kind": "string"}]},
        ),
        (tuple[int, ...], {"kind": "sequence", "items": {"kind": "integer"}}),
        (set[str], {"kind": "sequence", "items": {"kind": "string"}, "unique": True}),
        (dict[str, bool], {"kind": "mapping", "values": {"kind": "boolean"}}),
        (Annotated[int, Gt(0)], {"kind": "integer", "minimum": 1}),
        (
            int | str,
            {"kind": "union", "options": [{"kind": "integer"}, {"kind": "string"}]},
        ),
        (
            Annotated[dict[str, int], MinLen(1), MaxLen(3)],
            {
                "kind": "mapping",
                "values": {"kind": "integer"},
                "min_items": 1,
                "max_items": 3,
            },
        ),
        (
            Annotated[str, re.compile(r"^[A-Z]{2}\d+$")],
            {"kind": "string", "pattern": r"^[A-Z]{2}\d+$"},
        ),
        (
            Array1D[np.float64],
            {"kind": "array", "items": {"kind": "number"}, "dimensions": 1},
        ),
        (
            np.ndarray[tuple[Literal[3], int], np.dtype[np.uint8]],
            {
                "kind": "array",
                "items": {"kind": "integer", "minimum": 0},
                "dimensions": 2,
                "shape": [3, None],
            },
        ),
        # The number of dimensions isn't known.
        (
            np.ndarray[tuple[int, ...], np.dtype[np.float64]],
            {"kind": "any", "python": "ndarray"},
        ),
    ],
)
def test_type_expressions(hint, expected):
    assert type_expr(hint) == expected


def test_write_catalog_writes_both_documents(namespace, tmp_path):
    path = tmp_path / "catalog.yml"
    write_catalog(namespace, path, revision=1)
    catalog, registry = yaml.safe_load_all(path.read_text())
    _assert_valid(catalog)
    _assert_valid(registry)
    assert "scan" in catalog["plans"]
    assert "motor" in registry["devices"]


class _Image:
    def __class_getitem__(cls, args):
        rows, columns, scalar = args
        return np.ndarray[tuple[rows, columns], np.dtype[scalar]]


@dataclasses.dataclass
class _Spot:
    x: float


@pytest.mark.parametrize(
    ("hint", "target"),
    [
        (int, float),
        (bool, bool | None),
        (Annotated[float, Ge(1)], Annotated[float, Gt(0)]),
        (tuple[int, int], list[float]),
        (list[SimMotor], Sequence[Movable]),
        (SimMotor, Movable | list[Movable]),
        (_Spot | None, _Spot | None),
        (Any, Readable),
        (_Image[Literal[4], int, np.int32], _Image[int, int, np.float64]),
    ],
)
def test_hints_whose_values_all_fit_a_type(hint, target):
    assert hint_mismatch(hint, type_expr(target)) is None


@pytest.mark.parametrize(
    ("hint", "target", "reason"),
    [
        (float, int, "may not be an integer"),
        (int | None, int, "may be None"),
        (Annotated[float, Ge(0)], Annotated[float, Gt(0)], "exclusive minimum 0"),
        (list[float], tuple[float, float], "is not"),
        (SimMotor, Slits, "SimMotor is not one of"),
        (SimPointDetector, Movable, "SimPointDetector is not Movable"),
        (str, _Spot, "is not"),
        (Array1D[np.float64], _Image[int, int, np.float64], "1 dimensions, not 2"),
        (_Image[int, int, np.int32], _Image[Literal[4], int, np.int32], "dimension 0"),
        (_Image[int, int, np.float64], _Image[int, int, np.int32], "an element"),
    ],
)
def test_hints_whose_values_may_not_fit_a_type(hint, target, reason):
    mismatch = hint_mismatch(hint, type_expr(target))
    assert mismatch is not None and reason in mismatch


def test_classes_are_named_by_the_shallowest_package_re_exporting_them(monkeypatch):
    package, private = types.ModuleType("pkg"), types.ModuleType("pkg._impl")

    class Outer:
        class Inner:
            pass

    for cls in (Outer, Outer.Inner):
        monkeypatch.setattr(cls, "__module__", "pkg._impl")
    Outer.__qualname__, Outer.Inner.__qualname__ = "Outer", "Outer.Inner"
    private.Outer = package.Outer = Outer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pkg", package)
    monkeypatch.setitem(sys.modules, "pkg._impl", private)
    assert qualified_name(Outer) == "pkg.Outer"
    assert qualified_name(Outer.Inner) == "pkg.Outer.Inner"
    del package.Outer  # type: ignore[attr-defined]
    assert qualified_name(Outer.Inner) == "pkg._impl.Outer.Inner"


def test_classes_named_with_a_private_part_are_left_out(RE):
    from ophyd_async.sim import PatternGenerator

    with init_devices(mock=True):
        det = SimPointDetector(PatternGenerator(), name="det")
    (node,) = device_registry({"det": det})["devices"].values()
    channel = node["children"]["channel"]["children"]["1"]["classes"]
    # SimPointDetectorChannel is only importable from ophyd_async.sim._point_detector.
    assert channel == ["ophyd_async.core.StandardReadable", "ophyd_async.core.Device"]
    from ophyd_async.sim._point_detector import SimPointDetectorChannel

    with pytest.raises(TypeError, match="not a public class"):
        Excluding(SimPointDetectorChannel)


def test_registry_marks_mock_and_baseline_devices(RE):
    from bluesky.preprocessors import SupplementalData

    with init_devices(mock=True):
        mocked = SimMotor(name="mocked")
    with init_devices():
        real = SimMotor(name="real")
    RE.preprocessors.append(SupplementalData(baseline=[real, mocked.velocity]))
    devices = device_registry(
        {"mocked": mocked, "real": real, "RE": RE}, describe=False
    )["devices"]
    assert devices["mocked"]["mock"] is True
    assert devices["mocked"]["children"]["velocity"]["mock"] is True
    assert "mock" not in devices["real"]
    assert devices["real"]["baseline"] is True
    assert devices["mocked"]["children"]["velocity"]["baseline"] is True
    assert "baseline" not in devices["mocked"]
    # Only a RunEngine's one SupplementalData counts.
    sd = SupplementalData(baseline=[mocked])
    devices = device_registry({"mocked": mocked, "sd": sd}, describe=False)["devices"]
    assert "baseline" not in devices["mocked"]
    RE.preprocessors.append(sd)
    devices = device_registry({"real": real, "RE": RE}, describe=False)["devices"]
    assert "baseline" not in devices["real"]


@pytest.mark.parametrize(
    ("datakey", "expected"),
    [
        ({"dtype": "number", "shape": []}, {"kind": "number"}),
        (
            {"dtype": "integer", "shape": [], "dtype_numpy": "<u2"},
            {"kind": "integer", "minimum": 0},
        ),
        (
            {"dtype": "string", "shape": [], "enum_strs": ["Off", "On"]},
            {"kind": "literal", "values": ["Off", "On"]},
        ),
        (
            {"dtype": "string", "shape": [], "choices": ["A", "B"]},
            {"kind": "literal", "values": ["A", "B"]},
        ),
        # The current shape isn't a fixed one.
        (
            {"dtype": "array", "shape": [512, 256], "dtype_numpy": "<f8"},
            {"kind": "array", "items": {"kind": "number"}, "dimensions": 2},
        ),
        (
            {"dtype": "array", "shape": [8]},
            {"kind": "array", "items": {"kind": "any"}, "dimensions": 1},
        ),
        ({"dtype": "array", "shape": []}, None),
    ],
)
def test_datakey_types(datakey, expected):
    assert datakey_type({"source": "x", **datakey}) == expected


class _Camera(ophyd.Device):
    image = ophyd.Component(ophyd.Signal, value=np.zeros((4, 3)))
    mode = ophyd.Component(ophyd.Signal, value="Off")


def test_ophyd_signals_take_their_type_from_their_datakey():
    devices = device_registry({"cam": _Camera(name="cam")})["devices"]
    children = devices["cam"]["children"]
    movable = "bluesky.protocols.Movable"
    assert children["image"]["type_arguments"][movable] == [
        {"kind": "array", "items": {"kind": "any"}, "dimensions": 2}
    ]
    assert children["mode"]["type_arguments"][movable] == [{"kind": "string"}]
    assert "type_arguments" not in devices["cam"]
    assert (
        device_registry({"cam": _Camera(name="cam")}, describe=False)["devices"]["cam"][
            "children"
        ]["mode"].get("type_arguments")
        is None
    )


@dataclasses.dataclass
class _Exposure:
    time: Annotated[float, Label("Exposure time")] = 0.1


def _labelled(
    gap: Annotated[float, Label("Gap width"), Units("mm")],
    exposure: _Exposure | None = None,
):
    yield from bps.null()


def test_labels_are_ui_hints_and_leave_names_alone():
    gap, exposure = describe_plan("labelled", _labelled, {})["parameters"]
    assert gap["name"] == "gap"
    assert gap["ui"] == {"label": "Gap width"}
    assert gap["type"] == {"kind": "number", "units": "mm"}
    [time] = exposure["type"]["of"]["fields"]
    assert time["name"] == "time"
    assert time["ui"] == {"label": "Exposure time"}
    with pytest.raises(TypeError, match="non-empty string"):
        Label(" ")
