"""Startup for a small simulated beamline, then write its plan and device catalog.

Like an IPython startup profile: create a RunEngine and some ophyd-async sim
devices, import the plans (defined in
:mod:`bluesky_manifest.examples.sim_beamline`), then describe everything in this
module's namespace and write it to ``sim_beamline_catalog.yml`` next to this
script, then checks a couple of plan calls against it, as a client would.

Run with::

    uv run python examples/sim_beamline.py
"""

import os
import sys
from pathlib import Path
from tempfile import gettempdir

from bluesky.plan_stubs import mv  # noqa: F401
from bluesky.plans import scan  # noqa: F401
from bluesky.preprocessors import SupplementalData
from bluesky.run_engine import RunEngine
from ophyd_async.core import (
    StaticFilenameProvider,
    StaticPathProvider,
    init_devices,
    soft_signal_rw,
)
from ophyd_async.sim import (
    PatternGenerator,
    SimBlobDetector,
    SimMotor,
    SimPointDetector,
    SimStage,
)

from bluesky_manifest import (
    PlanCatalog,
    Value,
    load_catalog,
    validate_call,
    write_catalog,
)
from bluesky_manifest.examples.sim_beamline import (  # noqa: F401
    count_detectors,
    grid_scan,
    line_scan,
    list_scan,
    measure_sample,
    move_stage,
    set_exposure,
)
from bluesky_manifest.model import RecordType

# The RunEngine owns the event loop the ophyd-async devices connect in.
RE = RunEngine()

pattern_generator = PatternGenerator()
path_provider = StaticPathProvider(StaticFilenameProvider("blob"), Path(gettempdir()))

with init_devices():
    stage = SimStage(pattern_generator)
    det = SimPointDetector(pattern_generator, num_channels=3)
    blob = SimBlobDetector(path_provider, pattern_generator)
    theta = SimMotor(instant=True)

temperature = soft_signal_rw(float, 295.0, units="K", name="temperature")

# Read the temperature at the start and end of every run.
RE.preprocessors.append(SupplementalData(baseline=[temperature]))


# Color the results when writing to a terminal; see https://no-color.org.
_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _status(ok: bool) -> str:
    text, code = ("ok", "32") if ok else ("invalid", "31")
    return f"\033[{code}m[{text}]\033[0m" if _COLOR else f"[{text}]"


# -- Plan calls ---------------------------------------------------------------


def calls(catalog: PlanCatalog) -> list[tuple[str, dict[str, Value]]]:
    """Return ``PlanCall`` documents, as a client would send them.

    Arguments are JSON values, with devices as ``{"$device": path}`` and records
    as ``{"$record": name, <field>: <value>, ...}``. ``args`` and ``kwargs`` may
    be left out. A client needs nothing from the beamline's namespace: enum
    arguments are given by value, and the record's name is read from the type
    of the plan's ``setup`` parameter in the catalog.
    """
    setup_type = catalog["grid_scan"].parameter("setup").type
    assert isinstance(setup_type, RecordType)
    grid_setup = setup_type.name
    return [
        # Valid calls.
        (
            "count with keyword arguments",
            {
                "plan": "count_detectors",
                "args": [[{"$device": "det"}]],
                "kwargs": {"num": 5, "delay": 0.1},
            },
        ),
        (
            "count a DeviceVector child and a second detector",
            {
                "plan": "count_detectors",
                "kwargs": {
                    "detectors": [{"$device": "det.channel[1]"}, {"$device": "blob"}]
                },
            },
        ),
        (
            "line scan, the enum given by value",
            {
                "plan": "line_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, 0, 2],
                "kwargs": {"shutter": "Closed"},
            },
        ),
        (
            "list scan of a stage axis",
            {
                "plan": "list_scan",
                "args": [[{"$device": "det"}], {"$device": "stage.x"}, [0, 2.5, 5]],
            },
        ),
        (
            "grid scan with a full record",
            {
                "plan": "grid_scan",
                "args": [
                    {
                        "$record": grid_setup,
                        "stage": {"$device": "stage"},
                        "detectors": [{"$device": "det"}, {"$device": "blob"}],
                        "step": 0.25,
                    }
                ],
                "kwargs": {"half_width": 1.0},
            },
        ),
        (
            "grid scan relying on defaults, the record named by the catalog",
            {
                "plan": "grid_scan",
                "args": [
                    {
                        "$record": grid_setup,
                        "stage": {"$device": "stage"},
                        "detectors": [],
                    }
                ],
            },
        ),
        (
            "measure a sample with metadata",
            {
                "plan": "measure_sample",
                "args": [[{"$device": "det"}], "AB1234"],
                "kwargs": {"metadata": {"operator": "jwlodek", "note": "first light"}},
            },
        ),
        (
            "set exposure in milliseconds",
            {
                "plan": "set_exposure",
                "args": [{"$device": "det"}, 50],
                "kwargs": {"unit_hint": "ms"},
            },
        ),
        (
            "line scan, the enum given by its value",
            {
                "plan": "line_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, -1, 1, 21],
                "kwargs": {"shutter": "Open"},
            },
        ),
        (
            "grid scan, leaving out kwargs",
            {
                "plan": "grid_scan",
                "args": [
                    {
                        "$record": grid_setup,
                        "stage": {"$device": "stage"},
                        "detectors": [{"$device": "det"}],
                    }
                ],
            },
        ),
        (
            "measure a sample, all by keyword",
            {
                "plan": "measure_sample",
                "kwargs": {
                    "detectors": [{"$device": "det.channel[2]"}],
                    "sample_id": "CD0042",
                    "metadata": {"operator": "jwlodek"},
                },
            },
        ),
        (
            "bluesky scan of two motors; its *args groups are built in",
            {
                "plan": "scan",
                "args": [
                    [{"$device": "det"}],
                    {"$device": "stage.x"},
                    -1,
                    1,
                    {"$device": "stage.y"},
                    0,
                    2,
                ],
                "kwargs": {"num": 5},
            },
        ),
        (
            "bluesky mv of a motor and a detector setting",
            {
                "plan": "mv",
                "args": [
                    {"$device": "theta"},
                    30,
                    {"$device": "det.acquire_time"},
                    0.2,
                ],
            },
        ),
        (
            "move two stage axes with a Cycler-annotated plan",
            {
                "plan": "move_stage",
                "args": [{"$device": "stage.x"}, 1.5, {"$device": "stage.y"}, -2],
            },
        ),
        # Invalid calls.
        (
            "bluesky scan with an unfinished motor group",
            {
                "plan": "scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, 0],
            },
        ),
        (
            "move three axes, one too far",
            {
                "plan": "move_stage",
                "args": [
                    {"$device": "stage.x"},
                    1,
                    {"$device": "stage.y"},
                    12,
                    {"$device": "theta"},
                    0,
                ],
            },
        ),
        (
            "move with the position before the axis",
            {"plan": "move_stage", "args": [1.5, {"$device": "stage.x"}]},
        ),
        ("unknown plan", {"plan": "move_to_the_moon"}),
        (
            "count zero times, with a string delay",
            {
                "plan": "count_detectors",
                "args": [[{"$device": "det"}]],
                "kwargs": {"num": 0, "delay": "fast"},
            },
        ),
        (
            "count with a non-integer number of readings",
            {
                "plan": "count_detectors",
                "args": [[{"$device": "det"}]],
                "kwargs": {"num": 2.5},
            },
        ),
        (
            "count a signal; detectors must be devices",
            {"plan": "count_detectors", "args": [[{"$device": "temperature"}]]},
        ),
        (
            "count a device that doesn't exist",
            {"plan": "count_detectors", "args": [[{"$device": "det2"}]]},
        ),
        (
            "line scan missing its stop position",
            {
                "plan": "line_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, 0],
            },
        ),
        (
            "line scan passing the keyword-only shutter by position",
            {
                "plan": "line_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, 0, 1, 11, "Open"],
            },
        ),
        (
            "line scan with too many points and an unknown shutter mode",
            {
                "plan": "line_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, 0, 1, 1001],
                "kwargs": {"shutter": "Half"},
            },
        ),
        (
            "line scan with an unexpected argument",
            {
                "plan": "line_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, 0, 1],
                "kwargs": {"speed": 2},
            },
        ),
        (
            "list scan with no detectors, a detector as the motor, too far a move",
            {"plan": "list_scan", "args": [[], {"$device": "det"}, [0, 12]]},
        ),
        (
            "list scan with a single position",
            {
                "plan": "list_scan",
                "args": [[{"$device": "det"}], {"$device": "theta"}, [1]],
            },
        ),
        (
            "grid scan on a motor rather than a SimStage, with a zero step",
            {
                "plan": "grid_scan",
                "args": [
                    {
                        "$record": grid_setup,
                        "stage": {"$device": "theta"},
                        "detectors": [{"$device": "det"}],
                        "step": 0,
                    }
                ],
            },
        ),
        (
            "grid scan with the wrong record type and a missing field",
            {
                "plan": "grid_scan",
                "args": [
                    {"$record": "my_beamline.OtherSetup", "stage": {"$device": "stage"}}
                ],
            },
        ),
        (
            "measure a sample with a malformed ID",
            {"plan": "measure_sample", "args": [[{"$device": "det"}], "sample-1"]},
        ),
        (
            "measure a sample with too much metadata",
            {
                "plan": "measure_sample",
                "args": [[{"$device": "det"}], "AB1234"],
                "kwargs": {
                    "metadata": {
                        "key0": "value",
                        "key1": "value",
                        "key2": "value",
                        "key3": "value",
                        "key4": "value",
                        "key5": "value",
                        "key6": "value",
                        "key7": "value",
                        "key8": "value",
                        "key9": "value",
                        "key10": "value",
                    }
                },
            },
        ),
        (
            "measure a sample with non-string and reserved metadata",
            {
                "plan": "measure_sample",
                "args": [[{"$device": "det"}], "AB1234"],
                "kwargs": {"metadata": {"run": 3, "$x": "y"}},
            },
        ),
        (
            "set exposure on the wrong detector type, in unknown units",
            {
                "plan": "set_exposure",
                "args": [{"$device": "blob"}, 0.1],
                "kwargs": {"unit_hint": "us"},
            },
        ),
        (
            "set exposure, giving it by position and by keyword",
            {
                "plan": "set_exposure",
                "args": [{"$device": "det"}, 0.1],
                "kwargs": {"exposure": 0.2},
            },
        ),
        (
            "set exposure to zero",
            {"plan": "set_exposure", "args": [{"$device": "det"}, 0]},
        ),
        (
            "line scan with a device given as a bare string",
            {"plan": "line_scan", "args": [[{"$device": "det"}], "theta", 0, 1]},
        ),
        (
            "grid scan with the record given as a plain object",
            {
                "plan": "grid_scan",
                "args": [{"stage": {"$device": "stage"}, "detectors": []}],
            },
        ),
    ]


if __name__ == "__main__":
    output = Path(__file__).with_name("sim_beamline_catalog.yml")
    write_catalog(globals(), output, revision=1)

    catalog, registry = load_catalog(output)
    print(f"Wrote {output}")
    print(f"  plans:   {', '.join(catalog)}")
    print(f"  devices: {', '.join(registry)}")

    print("\nValidating plan calls:")
    for description, call in calls(catalog):
        errors = validate_call(catalog, call, registry)
        print(f"\n{_status(not errors)} {description}")
        print(f"    {call}")
        for error in errors:
            print(f"    - {error}")
