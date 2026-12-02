"""Startup for a small simulated beamline, then write its plan and device catalog.

Like an IPython startup profile: create a RunEngine and some ophyd-async sim
devices, import the plans (defined in
:mod:`bluesky_manifest.examples.sim_beamline`), then describe everything in this
module's namespace and write it to ``sim_beamline_catalog.yml`` next to this
script.

Run with::

    uv run python examples/sim_beamline.py
"""

from pathlib import Path
from tempfile import gettempdir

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

from bluesky_manifest import load_catalog, write_catalog
from bluesky_manifest.examples.sim_beamline import (  # noqa: F401
    count_detectors,
    grid_scan,
    line_scan,
    set_exposure,
)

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


if __name__ == "__main__":
    output = Path(__file__).with_name("sim_beamline_catalog.yml")
    write_catalog(globals(), output, revision=1)

    catalog, registry = load_catalog(output)
    print(f"Wrote {output}")
    print(f"  plans:   {', '.join(catalog)}")
    print(f"  devices: {', '.join(registry)}")
