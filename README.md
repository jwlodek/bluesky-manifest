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
  its device classes (by public name), the bluesky protocols it satisfies, its type arguments (e.g. what `set()` accepts),
  hinted fields, each signal's event-model `DataKey`, and whether it is a mock
  or in the `SupplementalData` baseline.

The full format is in [docs/plan_device_schema.md](docs/plan_device_schema.md).
It is defined by the pydantic models in
[bluesky_manifest.model](src/bluesky_manifest/model.py), which Python clients
use directly. The JSON Schema (draft 2020-12) for other languages,
[src/bluesky_manifest/schemas/plan_device_catalog.schema.json](src/bluesky_manifest/schemas/plan_device_catalog.schema.json)
(also `bluesky_manifest.SCHEMA_PATH`), is generated from them.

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
`typing.Annotated` metadata, with `bluesky_manifest.Units` and `Doc` (a
description), [annotated-types](https://github.com/annotated-types/annotated-types)
(`Ge`, `Gt`, `Le`, `Lt`, `Interval`, `MultipleOf`, `MinLen`, `MaxLen`, `Len`),
and `re.compile(...)` for string patterns. See
[docs/plan_device_schema.md](docs/plan_device_schema.md#generating-types-from-python)
for the full mapping:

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

Device parameters can rule devices out: `Annotated[Movable, Excluding(Slits)]`
takes any movable but slits, and `Including(...)` makes exceptions, by class,
protocol or device name. `Only("theta", "stage.x")` allows just the named
devices, and `Excluding("stage.y")` rules one out by name. Device parameters
only take devices, not bare signals, unless annotated `WithSignals()`.

`*args` that come in groups, like bluesky's `motor, start, stop, ...`, are
described with `Cycler`: `*args: Annotated[Movable | float,
Cycler(Annotated[Movable, Label("Motor")], Annotated[float, Label("Start")],
Annotated[float, Label("Stop")])]`. Items are positional, so unnamed: `Label`
and `Doc` on an item give its display label and description, and a client can
label an unlabelled item by its type. `Label` works on parameters and record
fields too, as `ui.label`. bluesky's own `scan`, `mv`, `list_scan` and friends
get their cyclers automatically, with labels.

TypeVars share a type between parameters. In `def set_value[T](dev: Movable[T],
value: T)`, or `Cycler(Movable[T], T)` (as bluesky's `mv` gets), `value` is
checked against whatever the chosen device's `set()` takes; in
`def copy[T](src: Readable[T], dst: Movable[T])` the two devices must agree;
and with `def same[T: (int, float)](x: T, y: T)`, `x` and `y` must be the same
one. The registry records each device's type arguments (`type_arguments`),
found from its class's generic bases and its methods' signatures, and for an
ophyd-async signal from its `datatype` (an enum signal keeps its enum class),
or for an ophyd signal from its data key. numpy arrays are `array` types,
with their number of dimensions, any fixed sizes, and element type. `Annotated[Crop, Inline()]` asks forms to show a small
dataclass's fields on one line.

Two checks help clients working with Python values: `type_mismatch(expr, value)`
says why a value (enum members and dataclass instances included) doesn't fit a
type expression, and `hint_mismatch(hint, expr)` why values of a type hint may
not, e.g. whether a plan's return type fits another plan's parameter.

### Reading a catalog

`load_catalog` reads and validates a catalog file into the pydantic models,
which have lookups. A document that doesn't match the format raises
`pydantic.ValidationError`; `PlanCatalog.from_dict` and `DeviceRegistry.from_dict`
do the same for documents received some other way, and `to_dict()` writes them
back.

```python
from bluesky_manifest import load_catalog

catalog, registry = load_catalog("catalog.yml")
plan = catalog["line_scan"]
[p.name for p in plan.parameters]
registry.node("stage.x")  # nodes are addressed by path
registry.find(plan.parameters[1].type)  # devices that fit "motor"
```

Type expressions are models too, one per `kind` (`NumberType`, `DeviceType`,
`RecordType`, ...), so `plan.parameter("num").type.maximum` is typed.

### Validating calls

A `PlanCall` document names a plan and gives its arguments as JSON values, with
devices, plans and records as tagged objects. Any client can write one directly:

```python
call = {
    "plan": "list_scan",
    "args": [[], {"$device": "det"}, [0, 12]],
}
```

A client needs nothing from the beamline's namespace to write one: enum
arguments are given by value, and a record's name is the `name` of its type in
the catalog:

```python
from bluesky_manifest.model import RecordType

setup = catalog["grid_scan"].parameter("setup").type
assert isinstance(setup, RecordType)
{
    "plan": "grid_scan",
    "args": [{"$record": setup.name, "stage": {"$device": "stage"}, "detectors": []}],
}
```

`validate_call` checks a call against the catalog: every
argument's type, bounds, lengths, patterns and enum choices, that required
arguments are given once, and that there are no unknown ones. With a registry,
device arguments must also be devices that fit the parameter:

```python
from bluesky_manifest import validate_call

validate_call(catalog, call, registry)
# ['detectors: [] should be non-empty',
#  "motor.$device: 'det' is not 'stage.x', 'stage.y' or 'theta'",
#  'positions[1]: 12 is greater than the maximum of 10']
```

Python clients can also validate arguments by name with a pydantic model of the
plan's parameters, built from the catalog:

```python
Model = catalog["list_scan"].call_model(registry)
Model.model_validate(
    {"detectors": [{"$device": "det"}], "motor": {"$device": "theta"}, "positions": [0, 1]}
)  # raises pydantic.ValidationError if anything is wrong
```

Values are checked strictly, as JSON: `"5"` is not a number. The same model
gives clients in other languages a JSON Schema: `call_schema(plan, registry)`
returns the schema of a whole call, and `value_schema(type_expr)` that of a
single value, for any draft 2020-12 validator.

## Example

[examples/sim_beamline.py](examples/sim_beamline.py) is a small startup script
for a simulated beamline. It creates a `RunEngine` and some ophyd-async sim
devices (`SimStage`, `SimPointDetector`, `SimBlobDetector`, `SimMotor` and a
soft signal), imports seven plans and bluesky's own `scan` and `mv`, writes the catalog of
its own namespace, and then validates calls against it (`calls()`, 14 valid and
24 invalid), printing
what is wrong with each. The calls are plain `PlanCall` dictionaries, read the
`GridSetup` record's name from the catalog, and give enum arguments by value,
so they need nothing from the beamline's namespace:

```text
Wrote examples/sim_beamline_catalog.yml
  plans:   count_detectors, grid_scan, line_scan, list_scan, measure_sample, set_exposure
  devices: blob, det, stage, temperature, theta

Validating plan calls:

[ok] list scan of a stage axis
    {'plan': 'list_scan', 'args': [[{'$device': 'det'}], {'$device': 'stage.x'}, [0, 2.5, 5]]}
...
[invalid] grid scan on a motor rather than a SimStage, with a zero step
    {'plan': 'grid_scan', 'args': [{'$record': 'bluesky_manifest.examples.sim_beamline.GridSetup', 'stage': {'$device': 'theta'}, 'detectors': [{'$device': 'det'}], 'step': 0}]}
    - setup.stage.$device: 'theta' is not 'stage'
    - setup.step: 0 is less than or equal to the minimum of 0
...
[invalid] measure a sample with non-string and reserved metadata
    {'plan': 'measure_sample', 'args': [[{'$device': 'det'}], 'AB1234'], 'kwargs': {'metadata': {'run': 3, '$x': 'y'}}}
    - metadata.run: 3 is not of type 'string'
    - metadata: key '$x' may not start with '$'
```

The plans, and the `ShutterMode` enum and `GridSetup` dataclass they take, are
defined in [bluesky_manifest.examples.sim_beamline](src/bluesky_manifest/examples/sim_beamline.py).
Keeping them in an importable module, apart from the startup script, gives them
real qualified names in the catalog (`bluesky_manifest.examples.sim_beamline.GridSetup`)
rather than `__main__`. Between them they show:

| Plan              | Shows                                                               |
| ----------------- | ------------------------------------------------------------------- |
| `count_detectors` | a sequence of at least one `Readable` (`MinLen(1)`), integer and unit constraints |
| `line_scan`       | a `Movable` device, required numbers, a keyword-only `Enum`        |
| `list_scan`       | a length-limited list (`Len(2, 50)`) whose items have units and bounds |
| `measure_sample`  | a regex `pattern` on a string, a size-limited `dict`, and `Doc` descriptions |
| `grid_scan`       | a dataclass parameter (`record`) holding a device class and devices |
| `set_exposure`    | a concrete device class (`SimPointDetector`) and a `Literal`       |
| `move_stage`      | a `Cycler`: `*moves` in groups of axis and position                |
| `scan`, `mv`      | bluesky's plans, whose `*args` cyclers are built in                |

The generated file is
[examples/sim_beamline_catalog.yml](examples/sim_beamline_catalog.yml).

## Development

```bash
uv run pytest              # tests, including JSON Schema validation
uv run ruff check src tests examples
uv run ruff format src tests examples
uv run bluesky-manifest-schema  # regenerate the JSON Schema after changing a model
```

The tests fail if the committed JSON Schema is out of date with the models.

The package version comes from git tags via
[hatch-vcs](https://github.com/ofek/hatch-vcs): tag a release (e.g. `v0.2.0`)
and the build picks it up. Between tags, versions look like
`0.1.dev3+g1234abc`. The build writes it to `src/bluesky_manifest/_version.py`,
which git ignores, and it is available as `bluesky_manifest.__version__`.
