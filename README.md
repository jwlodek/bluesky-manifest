# bluesky-manifest

Describe [bluesky](https://blueskyproject.io/bluesky) plans and
[ophyd-async](https://blueskyproject.io/ophyd-async) (or ophyd) devices as a
JSON/YAML **catalog**, so a client (a GUI, a web form, a remote queue) can tell
which plans exist, what each parameter accepts, and which devices can be passed
to them, without importing or evaluating any Python.

The catalog has two documents:

- **`PlanCatalog`**: every plan (generator function) in a namespace, with its
  parameters as typed trees (`number` with units and limits, `enum`, `device`
  with required protocols/classes, `record` for dataclasses, and so on),
  defaults, and descriptions taken from numpydoc/Google/reST docstrings.
- **`DeviceRegistry`**: every device and signal in the namespace as a tree, with
  its class hierarchy, the bluesky protocols it satisfies, what `set()` accepts,
  hinted fields, and each signal's event-model `DataKey`.

The full format is in [docs/plan_device_schema.md](docs/plan_device_schema.md).
The JSON Schema (draft 2020-12) is
[src/bluesky_manifest/schemas/plan_device_catalog.schema.json](src/bluesky_manifest/schemas/plan_device_catalog.schema.json),
which you can also get from `bluesky_manifest.SCHEMA_PATH`.

## Installation

```bash
pip install bluesky-manifest
# or, with the ophyd-async sim devices the example uses:
pip install "bluesky-manifest[examples]"
```

For development, with [uv](https://docs.astral.sh/uv/):

```bash
uv sync
```

## Usage

### Writing a catalog

`write_catalog` takes a namespace (a mapping of names to objects, such as the
IPython `user_ns` or a module's `globals()`) and writes both documents to one
YAML file:

```python
from bluesky_manifest import write_catalog

write_catalog(get_ipython().user_ns, "catalog.yml")
```

Names starting with `_` are skipped. To build the documents as dicts instead,
use `plan_catalog(namespace)` and `device_registry(namespace)`.

### Describing parameters

Parameter types come from type hints. Units and constraints go in
`typing.Annotated` metadata, with `bluesky_manifest.Units` and
[annotated-types](https://github.com/annotated-types/annotated-types)
(`Ge`, `Gt`, `Le`, `Lt`, `MultipleOf`, `MinLen`, `MaxLen`):

```python
from typing import Annotated

from annotated_types import Ge, Le
from bluesky.protocols import Movable, Readable

from bluesky_manifest import Units


def line_scan(
    detectors: list[Readable],
    motor: Movable,
    start: Annotated[float, Units("mm")],
    stop: Annotated[float, Units("mm")],
    num: Annotated[int, Ge(2), Le(1000)] = 11,
):
    """Step a motor between two positions and read detectors at each point."""
    ...
```

becomes:

```yaml
- name: motor
  kind: positional_or_keyword
  type:
    kind: device
    protocols:
    - Movable
  required: true
- name: num
  kind: positional_or_keyword
  type:
    kind: integer
    minimum: 2
    maximum: 1000
  required: false
  default: 11
```

A client offers a device for a `device` parameter only if the device's registry
entry has all the required `protocols` (and one of the `classes`, if any are
given).

### Reading a catalog

`load_catalog` gives typed, read-only views with lookups:

```python
from bluesky_manifest import load_catalog

catalog, registry = load_catalog("catalog.yml")
plan = catalog["line_scan"]
[p.name for p in plan.parameters]
registry.node("stage.x")  # nodes are addressed by path
registry.find(plan.parameters[1].type)  # devices that fit "motor"
```

## Example

[examples/sim_beamline.py](examples/sim_beamline.py) is a small startup script
for a simulated beamline. It creates a `RunEngine` and some ophyd-async sim
devices (`SimStage`, `SimPointDetector`, `SimBlobDetector`, `SimMotor` and a
soft signal), imports four plans, and writes the catalog of its own namespace:

```bash
uv run python examples/sim_beamline.py
```

```text
Wrote examples/sim_beamline_catalog.yml
  plans:   count_detectors, grid_scan, line_scan, set_exposure
  devices: blob, det, stage, temperature, theta
```

The plans, and the `ShutterMode` enum and `GridSetup` dataclass they take, are
defined in [bluesky_manifest.examples.sim_beamline](src/bluesky_manifest/examples/sim_beamline.py).
Keeping them in an importable module, apart from the startup script, gives them
real qualified names in the catalog (`bluesky_manifest.examples.sim_beamline.GridSetup`)
rather than `__main__`. Between them they show:

| Plan              | Shows                                                               |
| ----------------- | ------------------------------------------------------------------- |
| `count_detectors` | a sequence of `Readable` devices, integer and unit constraints     |
| `line_scan`       | a `Movable` device, required numbers, a keyword-only `Enum`        |
| `grid_scan`       | a dataclass parameter (`record`) holding a device class and devices |
| `set_exposure`    | a concrete device class (`SimPointDetector`) and a `Literal`       |

The generated file is
[examples/sim_beamline_catalog.yml](examples/sim_beamline_catalog.yml).

## Development

```bash
uv run pytest              # tests, including JSON Schema validation
uv run ruff check src tests examples
uv run ruff format src tests examples
```

The package version comes from git tags via
[hatch-vcs](https://github.com/ofek/hatch-vcs): tag a release (e.g. `v0.2.0`)
and the build picks it up. Between tags, versions look like
`0.1.dev3+g1234abc`. The build writes it to `src/bluesky_manifest/_version.py`,
which git ignores, and it is available as `bluesky_manifest.__version__`.
