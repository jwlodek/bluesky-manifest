"""Plans and parameter types for a small simulated beamline.

Used by ``examples/sim_beamline.py``, which creates the ophyd-async sim devices
and writes the catalog. The plans and records live in an importable module so
their qualified names in the catalog are real import paths (e.g.
``bluesky_manifest.examples.sim_beamline.GridSetup``) rather than ``__main__``.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Sequence
from typing import Annotated, Literal

import bluesky.plan_stubs as bps
import bluesky.plans as bp
from annotated_types import Ge, Gt, Le
from bluesky.protocols import Movable, Readable
from ophyd_async.sim import SimPointDetector, SimStage

from bluesky_manifest import Units


class ShutterMode(enum.Enum):
    """How the shutter is driven during a scan."""

    OPEN = "Open"
    CLOSED = "Closed"
    AUTO = "Auto"


@dataclasses.dataclass(frozen=True)
class GridSetup:
    """A 2D grid over a sample stage.

    Attributes
    ----------
    stage : SimStage
        The stage to scan.
    detectors : Sequence[Readable]
        What to read at each point.
    step : float
        Grid spacing.
    """

    stage: SimStage
    detectors: Sequence[Readable]
    step: Annotated[float, Units("mm"), Gt(0)] = 0.5


def count_detectors(
    detectors: Sequence[Readable],
    num: Annotated[int, Ge(1)] = 1,
    delay: Annotated[float, Units("s"), Ge(0)] = 0.0,
):
    """Take a number of readings from some detectors.

    Parameters
    ----------
    detectors : Sequence[Readable]
        The detectors to read.
    num : int
        How many readings to take.
    delay : float
        Time between readings.
    """
    yield from bp.count(list(detectors), num=num, delay=delay)


def line_scan(
    detectors: Sequence[Readable],
    motor: Movable,
    start: Annotated[float, Units("mm")],
    stop: Annotated[float, Units("mm")],
    num: Annotated[int, Ge(2), Le(1000)] = 11,
    *,
    shutter: ShutterMode = ShutterMode.AUTO,
):
    """Step a motor between two positions and read detectors at each point.

    Parameters
    ----------
    detectors : Sequence[Readable]
        The detectors to read.
    motor : Movable
        The motor to step.
    start : float
        First position.
    stop : float
        Last position.
    num : int
        Number of points, including both ends.
    shutter : ShutterMode
        How to drive the shutter.
    """
    yield from bp.scan(list(detectors), motor, start, stop, num=num)


def grid_scan(setup: GridSetup, half_width: Annotated[float, Units("mm")] = 2.0):
    """Raster a stage over a square grid centered on the current position.

    Parameters
    ----------
    setup : GridSetup
        Stage, detectors and grid spacing.
    half_width : float
        Half the width of the grid.
    """
    num = int(2 * half_width / setup.step) + 1
    yield from bp.grid_scan(
        list(setup.detectors),
        setup.stage.y,
        -half_width,
        half_width,
        num,
        setup.stage.x,
        -half_width,
        half_width,
        num,
    )


def set_exposure(
    detector: SimPointDetector,
    exposure: Annotated[float, Units("s"), Gt(0)] = 0.1,
    unit_hint: Literal["s", "ms"] = "s",
):
    """Set the acquire time of a point detector.

    Parameters
    ----------
    detector : SimPointDetector
        The detector to configure.
    exposure : float
        The new acquire time.
    unit_hint : {"s", "ms"}
        Units ``exposure`` is given in.
    """
    seconds = exposure / 1000 if unit_hint == "ms" else exposure
    yield from bps.mv(detector.acquire_time, seconds)
