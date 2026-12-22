# Plan and device catalog schema

> **Note:** This is a **proposed** format. It is intended to replace the
> Queue Server's plan description format (`allowed_plans` / `allowed_devices`).

A GUI client needs to know which plans it can run, what each parameter
accepts, and which devices exist and what they can do. In process, the GUI can
inspect Python objects directly: `isinstance` checks, the device tree,
`describe()`, signal datatypes. This schema carries the same information as
JSON, so a client can behave the same way whether the plans run in process or
on a remote server.

The format is defined by the pydantic models in `bluesky_manifest.model`. The
JSON Schema,
[`plan_device_catalog.schema.json`](../src/bluesky_manifest/schemas/plan_device_catalog.schema.json)
(draft 2020-12), is generated from them with `uv run bluesky-manifest-schema`.

## Design

- **Plans say what they need; devices say what they are.** A device parameter
  lists the protocols and classes it requires. The client works out which
  devices qualify by checking the device registry, so the choices are never
  stale and are always checked the same way.
- **Types are trees, not strings.** `list[Movable | None]` becomes nested
  objects the client can walk, rather than a Python string it would have to
  evaluate.
- **Values are JSON.** Defaults and arguments are JSON values. Devices, plans
  and records are tagged objects (`{"$device": ...}`), so they can't be
  mistaken for strings.
- **Signals reuse event-model.** A signal's dtype, shape, units, precision,
  limits and enum choices are its `DataKey`, exactly as `describe()` returns
  it.
- **Changes are incremental.** Both documents have a `revision`. Clients cache
  the registry and apply deltas instead of re-fetching it.

There are four documents, distinguished by their top-level keys:

| Document         | Top-level keys                               | Purpose                                  |
| ---------------- | -------------------------------------------- | ---------------------------------------- |
| `PlanCatalog`    | `schema_version`, `revision`, `plans`        | The plans that may be run.               |
| `DeviceRegistry` | `schema_version`, `revision`, `devices`      | The devices that exist and what they do. |
| `RegistryDelta`  | `schema_version`, `base_revision`, `revision` | Changes to the registry.                 |
| `PlanCall`       | `plan`, `args`, `kwargs`                     | A request to run a plan.                 |

## Plan catalog

`plans` maps each plan name to a plan:

| Key             | Type             | Meaning                                                                           |
| --------------- | ---------------- | --------------------------------------------------------------------------------- |
| `name`          | string           | Plan name, as passed in a `PlanCall`.                                             |
| `module`        | qualified name   | Where the plan is defined.                                                        |
| `description`   | string           | Docstring summary.                                                                |
| `parameters`    | list             | In signature order; see below.                                                    |
| `gui_supported` | bool             | False if a required parameter cannot be entered in a form (e.g. type `any`).      |
| `type_variables` | object          | Name to type variable; see [Type variables](#type-variables).                     |
| `ui`            | [UI hints](#ui-hints) | Optional presentation hints.                                                 |

Each parameter has:

| Key           | Type                       | Meaning                                                                                       |
| ------------- | -------------------------- | --------------------------------------------------------------------------------------------- |
| `name`        | identifier                 | Parameter name.                                                                               |
| `kind`        | string                     | `positional_only`, `positional_or_keyword`, `var_positional`, `keyword_only` or `var_keyword`. |
| `type`        | [type expression](#type-expressions) | What it accepts.                                                                    |
| `required`    | bool                       | True if it has no default.                                                                    |
| `default`     | [value](#values)           | The default, if not required.                                                                 |
| `description` | string                     | `Annotated[T, Doc("...")]`, else the plan's docstring `Parameters` section.                   |
| `ui`          | UI hints                   | Optional; `label` from `Annotated[T, Label("...")]`.                                          |

See [`examples/plan_catalog.json`](examples/plan_catalog.json).

## Type expressions

Every type is an object with a `kind`:

| `kind`     | Other keys                                                                                       | Python equivalent                    |
| ---------- | ------------------------------------------------------------------------------------------------ | ------------------------------------ |
| `number`   | `units`, `minimum`, `maximum`, `exclusive_minimum`, `exclusive_maximum`, `step`, `precision`     | `float`                              |
| `integer`  | `units`, `minimum`, `maximum`, `step`                                                            | `int`                                |
| `boolean`  |                                                                                                  | `bool`                               |
| `string`   | `min_length`, `max_length`, `pattern`                                                            | `str`                                |
| `literal`  | `values`                                                                                         | `Literal["a", "b"]`                  |
| `enum`     | `name`, `choices` (each a `value`, plus optional `label` and `description`)                      | an `Enum` subclass                   |
| `device`   | `protocols` (all required), `classes` (any one of), `signals`, `exclude_*`/`include_*`, `only_devices`, `arguments` | a device class or protocol           |
| `plan`     | `names`                                                                                          | a plan passed as an argument         |
| `sequence` | `items`, `min_items`, `max_items`, `unique`                                                      | `list[T]`, `Sequence[T]`             |
| `array`    | `items` (the element type), `dimensions`, `shape` (each dimension's size, or null if not fixed)   | `numpy.ndarray`; see [Arrays](#arrays) |
| `tuple`    | `items` (one type per position)                                                                  | `tuple[A, B]`                        |
| `mapping`  | `values`, `min_items`, `max_items`                                                               | `dict[str, T]`                       |
| `union`    | `options`                                                                                        | `A \| B`                             |
| `optional` | `of`                                                                                             | `T \| None`                          |
| `record`   | `name`, `description`, `fields`, `inline`                                                        | a dataclass; see [Records](#records) |
| `cycler`   | `items` (one per position in a group: `type`, `description`, `ui`), `min_groups`, `max_groups`   | `*args` in repeating groups; see [Cyclers](#cyclers) |
| `type_variable` | `name`                                                                                    | a TypeVar; see [Type variables](#type-variables) |
| `any`      | `python` (the annotation, for display)                                                           | anything else                        |

### Which devices satisfy a `device` type

A device node satisfies `{"kind": "device", ...}` if all of these hold:

1. every name in `protocols` is in the node's `protocols`;
2. if `classes` is given, at least one of them is in the node's `classes`.
   The node lists every public device class it inherits from, so this is an
   `isinstance` check;
3. the node is not a signal, unless `signals` is true (set it with
   `Annotated[Movable, WithSignals()]`; by default a `Movable` parameter
   doesn't offer every writable signal);
4. the node is not *excluded*, unless it is *included*. It is excluded if one
   of `exclude_classes` is in its `classes`, one of `exclude_protocols` in its
   `protocols`, or its path (with its canonical top-level name) is in
   `exclude_devices`; and included likewise by `include_classes`,
   `include_protocols` and `include_devices`;
5. if `only_devices` is given, the node's path (with its canonical top-level
   name) is one of them.

`Annotated` metadata sets the last two: `Excluding(*items)` excludes, and
`Including(*items)` includes, device classes, bluesky protocols, or device
names (paths such as `"stage.x"`). They only annotate a device class or
protocol, a union of them, or either `| None`; restrict a list's items with
`list[Annotated[Motor, Excluding(...)]]`. Anywhere else, the plan is left out
of the catalog with the error logged. For example,

```python
def align(
    motor: Annotated[Movable, Excluding(Slits), Including(SimMotor)],
    stage: Annotated[Movable, Excluding(Slits), Including("sample_x")],
): ...
```

offers every movable but slits, though including any `SimMotor` slits for
`motor` and the `sample_x` device for `stage`. Classes must be public device
classes (see [Qualified names](#qualified-names)), as the registry lists no others; a bad
argument raises `TypeError` when the plan is defined.

To allow only certain devices by name, use `Only(*names)`, e.g.
`Annotated[Movable, Only("theta", "stage.x")]`. A listed device must still fit
the type and not be excluded. `Excluding("name")` is the opposite: every
fitting device but the named ones. Without a registry, `validate_call` still
restricts the device to the listed names.

### Cyclers

bluesky plans take several motors in one `*args`, as repeating groups:
`scan(dets, motor1, start1, stop1, motor2, start2, stop2, num=5)`. A
`cycler` type, the type of a `var_positional` parameter only, says what each
position in a group is:

```python
def move_stage(
    *moves: Annotated[
        Movable | float,
        Cycler(
            Annotated[Movable, Label("Motor")],
            Annotated[float, Units("mm"), Doc("Where to move it."), Label("Position")],
            max_groups=2,
        ),
    ],
): ...
```

gives

```yaml
kind: cycler
items:
  - {type: {kind: device, protocols: [Movable]}, ui: {label: Motor}}
  - type: {kind: number, units: mm}
    description: Where to move it.
    ui: {label: Position}
min_groups: 1
max_groups: 2
```

Each item has its `type` and, optionally, a `description` (from `Doc`
metadata on the item) and `ui` hints, with `label` from `Label`. Items are
passed by position and always given, so unlike record fields they have no
`name`, `required` or `default`. Forms and messages show an item's label, or
else its type: `needs at least 1 group(s) of (Motor, Position)`, or
`(device, number)` unlabelled. Each item's type must fit the parameter's own
hint.

A cycler isn't a record: a record is one `$record` object built from keyword
arguments, may be nested anywhere, and names an importable class; a cycler's
values are flat positional arguments, repeated per group, only in `*args`,
with type variables that may be solved per group.

With `min_groups` above 0 the parameter is `required`. A `PlanCall` still
passes the arguments flat in `args`; `validate_call` checks they make whole
groups and names a bad one by its position in `*args`, e.g. `moves[3]`.
`call_model` takes them as a list of groups (one list per group). JSON Schema
can't describe repeating groups, so `call_schema` only checks that each
argument fits some item of a group, and the fewest arguments.

bluesky's own plans annotate these `*args` only as `Movable | Any`, so their
cyclers are built in (`KNOWN_CYCLERS`), with these labels: `mv` (Device,
Value), `mvr` (Device, Delta), `scan`, `rel_scan`, `inner_product_scan` and
`relative_inner_product_scan` (Motor, Start, Stop), `grid_scan` and
`rel_grid_scan` (Motor, Start, Stop, Num), and `list_scan`, `rel_list_scan`,
`list_grid_scan` and `rel_list_grid_scan` (Motor, Positions, a list of
numbers). Their motors accept
signals too. Grid scans are described in their current form, with snaking set
by the `snake_axes` keyword; the older form, with a snake bool after every
motor but the first, isn't one repeating group, so `validate_call` rejects it.
Likewise, `scan` and `rel_scan` declare `num=None` only to allow `num` as the
last of `*args`, so `KNOWN_PARAMETERS` makes their `num` a required integer of
at least 1.
`mv`'s cycler is `Cycler(Movable[T], T)`: each value is whatever its group's
device's `set()` takes (see [Type variables](#type-variables)).

### Type variables

A TypeVar shares a type between parameters. A plan declares its type
variables in `type_variables`, and each use names one:

```python
def set_value[T](dev: Movable[T], value: T): ...
def copy[T](src: Readable[T], dst: Movable[T]): ...
def same[T: (int, float, Mode)](x: T, y: T, z: list[T]): ...
```

gives, for `set_value`,

```yaml
type_variables:
  T: {}
parameters:
- {name: dev, type: {kind: device, protocols: [Movable],
                     arguments: {bluesky.protocols.Movable: [{kind: type_variable, name: T}]}}}
- {name: value, type: {kind: type_variable, name: T}}
```

A declaration has the TypeVar's constraints as `options` or its `bound`, and
`per_group: true` if it is only used in a cycler's items: then each group has
its own, as in `mv`'s `Cycler(Movable[T], T)`. Uses can be anywhere in a type
(`list[T]`, record fields, cycler items). A device type's `arguments` gives its
generic's type arguments: a type variable, or a fixed type
(`Movable[float]` takes only devices whose `Movable` argument is a `number`).
Both `TypeVar(...)` and `def f[T](...)` work.

In a call, each variable is bound:

1. by the devices that use it, from their nodes' `type_arguments`. They must
   agree (`copy`'s `src` and `dst` take the same type), and fit the declaration
   (a `numeric[T: (int, float)](dev: Movable[T], ...)` takes no enum devices);
2. otherwise, if it has `options`, by the first option that all its values fit
   (`same(1, 2.5, [3])` is all `number`s; `same(1, 2.5, ["A"])` is an error);
3. otherwise not at all: its uses take its bound, or anything.

Then each use is checked against its variable's type. Types match by kind and
structure, and an `integer` fits a `number`. A device whose type argument
isn't known (see below) doesn't bind, and isn't ruled out. Uses in a union's
options don't bind, as which option a value is for isn't known.

`validate_call` and `call_model` do this; `registry.find(type, variables,
bindings)` lists the devices that fit given the variables bound so far, so a
form can narrow `dst` once `src` is chosen, and a variable bound by a device
sets its uses' editors. `call_schema` can't express bindings: a use is its
options, its bound, or anything.

The registry gives each node's `type_arguments`, for each public generic it
is, found from its type only:

- its class's generic bases, followed through theirs: `SimMotor` is a
  `StandardMovable[float]`, so also a `Locatable[float]` and `Movable[float]`;
- for bluesky's generic protocols, often satisfied without being subclassed,
  the signatures of the object's methods matched against the protocol's:
  `def set(self, value: str)` makes it a `Movable[str]`.

An ophyd-async signal's type is set when it's made, not by its class, so its
`datatype` gives the argument of `Signal` and its generic bases, and of each of
`Readable`, `Movable`, `Locatable` and `Subscribable` it satisfies: a
`soft_signal_rw(Gain)` is a `Movable[Gain]`, an `enum` with `Gain`'s name and
choices. An argument still a TypeVar after these is left out.

A signal with no type from Python, such as an ophyd one, takes its value type
from its [data key](#device-registry) once described (`datakey_type`), for each
of `Readable`, `Movable`, `Locatable` and `Subscribable` it satisfies:

- the element type from `dtype_numpy`, else `dtype`; a string's `choices` (or
  ophyd's `enum_strs`) make it a `literal` of them, not an `enum`;
- a non-empty `shape` makes it an `array` with that many dimensions, but not
  those sizes, as a data key gives the current shape, not whether it's fixed.

ophyd reports a boolean signal's `dtype` as `integer`, and a soft signal's
array without `dtype_numpy`, so its elements are `any`.

The candidates are every top-level device and every descendant, addressed by
[path](#device-paths). The same check validates user input, so the dropdown
choices and the validation always agree.

### Generating types from Python

The in-process client builds type expressions from type hints
(`typing.get_type_hints`):

| Annotation                                          | Type expression                                                |
| --------------------------------------------------- | -------------------------------------------------------------- |
| `float`, `int`, `bool`, `str`                       | `number`, `integer`, `boolean`, `string`                       |
| `Literal[...]`                                      | `literal`                                                      |
| `Enum` subclass                                     | `enum`, with a choice per member, valued `member.value`         |
| runtime-checkable protocol from `bluesky.protocols` | `device` with `protocols: [name]`                              |
| ophyd or ophyd-async `Device` subclass              | `device` with `classes: [qualified name]`                      |
| `A \| B`, `Union[A, B]`                             | `union`; `optional` if one option is `None`                    |
| `list[T]`, `Sequence[T]`, `Iterable[T]`, `set[T]`   | `sequence` (`unique` for sets)                                 |
| `tuple[A, B]`, `tuple[T, ...]`                      | `tuple`, or `sequence` for the variadic form                   |
| `np.ndarray[tuple[int, int], np.dtype[np.float64]]`, `Array1D[np.float64]` | `array`; see [Arrays](#arrays)          |
| numpy scalar types, e.g. `np.float64`               | `number`, `integer` (`minimum: 0` if unsigned), `boolean`, `string` |
| `dict[str, T]`, `Mapping[str, T]`                   | `mapping`                                                      |
| dataclass                                           | `record`                                                       |
| `Annotated[T, ...]`                                 | `T`, with constraints taken from the metadata (see below)      |
| anything else                                       | `any`                                                          |

Constraints and units come from `typing.Annotated` metadata, so they are part
of the plan's signature, e.g.
`Annotated[float, Units("mm"), Ge(0)]` gives
`{"kind": "number", "units": "mm", "minimum": 0}`. A union of device classes
with no protocols in common becomes one `device` type with all the classes
listed, rather than a `union`.

`bluesky_manifest` implements this. `plan_catalog(namespace)` and
`device_registry(namespace)` build the two documents from the plans (generator
functions) and devices in a namespace, and `write_catalog` writes both to one
YAML file, e.g. from the IPython session:

```python
from bluesky_manifest import write_catalog

write_catalog(get_ipython().user_ns, "catalog.yml")
```

`Units`, `Doc`, `Label`, `Inline`, `Excluding`, `Including`, `Only`, `WithSignals` and
`Cycler` are in
`bluesky_manifest`; the
other constraints are
[annotated-types](https://github.com/annotated-types/annotated-types):

| Metadata                                 | Applies to                  | Gives                                              |
| ---------------------------------------- | --------------------------- | -------------------------------------------------- |
| `Ge`, `Le`, `Gt`, `Lt`, `Interval`       | `number`, `integer`         | `minimum`, `maximum`, `exclusive_*` (integers: inclusive bounds) |
| `MultipleOf`                             | `number`, `integer`         | `step`                                             |
| `MinLen`, `MaxLen`, `Len`                | `string`                    | `min_length`, `max_length`                         |
| `MinLen`, `MaxLen`, `Len`                | `sequence`, `mapping`       | `min_items`, `max_items`                           |
| `re.compile(...)`, or anything with a `pattern` string (e.g. pydantic `StringConstraints`) | `string` | `pattern` |
| `Doc("...")`, or anything with a `documentation` string (e.g. annotated-types' `doc()`, `typing_extensions.Doc`) | parameters, record fields, cycler items | `description`; takes precedence over docstrings |
| `Label("...")`                           | parameters, record fields, cycler items | `ui.label`, a display name; the `name` calls use stays the Python name |

Patterns are written as given. Keep to syntax that Python's `re` and
ECMAScript (which JSON Schema uses) agree on, so every client reads them the
same way. Other metadata, such as annotated-types predicates (`IsDigits`,
`LowerCase`, ...), is ignored: a client can't evaluate an arbitrary Python
function.

### Arrays

An `array` is passed as nested lists, `dimensions` deep, of `items` values:
`[[0, 1.5], [2, 3]]` for a 2-by-2 array of numbers. `shape`, if given, has a
size per dimension, null for one that may be any size; without it, every
dimension may be any size. A numpy hint must give its number of dimensions,
as the shape's tuple of sizes: `int` (or `Any`) for any size, `Literal[3]` for
a fixed one, e.g. `np.ndarray[tuple[Literal[3], int], np.dtype[np.uint8]]` is
`{"kind": "array", "items": {"kind": "integer", "minimum": 0},
"dimensions": 2, "shape": [3, null]}`. A hint without them, such as
`npt.NDArray[np.float64]` or a bare `np.ndarray`, is `any`. One array type fits
another of as many dimensions, whose fixed sizes it has, if its elements fit.

### Qualified names

Classes, enums and records are named `module.QualName`. If a
parent package re-exports the object, the shallowest such package is used, so
`ophyd_async.core._device.Device` is written as `ophyd_async.core.Device`. A
nested class follows its outer class's re-export (`pkg.Outer.Inner`). Only
packages that are already imported are checked, so naming never imports
anything. Plan parameter types and device nodes are named the same way, so
`classes` match as long as both sides are generated by the same code.

A name is *private* if any part of it starts with `_` (dunders such as
`__main__` aside): the class itself, or a module no package re-exports it from,
as in `ophyd_async.sim._point_detector.SimPointDetectorChannel`. Private
names may change between releases, so device nodes leave private classes out
of `classes`, and `Excluding`/`Including` refuse them. Enums and records are
still named, privately if need be, as a value must name its type.

## Values

Defaults and arguments are JSON:

| Python value             | JSON value                                         |
| ------------------------ | -------------------------------------------------- |
| `None`, bool, int, float, str | the same                                      |
| enum member              | its `value`                                        |
| list, tuple, set         | array                                              |
| `dict[str, T]`           | object, with no key starting with `$`              |
| device                   | `{"$device": "<path>"}`                            |
| plan                     | `{"$plan": "<name>"}`                              |
| dataclass instance       | `{"$record": "<qualified name>", <field>: <value>, ...}` |

A default that can't be represented (e.g. one computed at import time) is left
out, and the parameter is still marked not required: the plan supplies its own
default if the argument is omitted.

A `PlanCall` names the plan and gives its `args` and `kwargs` as values:

See [`examples/plan_call.json`](examples/plan_call.json).

### Validating a call

`bluesky_manifest.validate` turns a plan's parameters into a pydantic model,
`call_model(plan, registry)`, that validates the arguments by name, strictly as
JSON (no `"5"` for a number). Its JSON Schema (draft 2020-12) lets any client
check a `PlanCall` with an off-the-shelf validator:

| Type expression                     | JSON Schema                                                         |
| ----------------------------------- | ------------------------------------------------------------------- |
| `number`, `integer`                 | `type`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`; integers also `multipleOf` from `step` |
| `boolean`                           | `type`                                                              |
| `string`                            | `type`, `minLength`, `maxLength`, `pattern`                         |
| `literal`, `enum`                   | `enum` of the values                                                |
| `device`                            | `{"$device": path}`; with a registry, `path` is one of the devices that satisfy the type, exclusions included |
| `plan`                              | `{"$plan": name}`, from `names` if given                            |
| `sequence`                          | `array`, `items`, `minItems`, `maxItems`, `uniqueItems`             |
| `tuple`                             | `array` with `prefixItems`                                          |
| `array`                             | `array` of `array`s, `dimensions` deep, of the elements; a fixed size is `minItems` and `maxItems` |
| `mapping`                           | `object`, `additionalProperties`, `minProperties`, `maxProperties`  |
| `union`, `optional`                 | `anyOf` (with `null` for `optional`); in Python, only the option the value is meant for is checked, so errors are about that option |
| `record`                            | `object` with `$record` fixed to the record's name and a property per field |
| `cycler`                            | items of `args` after the positional parameters, each fitting some item of a group |
| `type_variable`                     | its options (`anyOf`), its bound's schema, or `{}`                  |
| `any`                               | `{}`                                                                |

`call_schema(plan, registry)` rearranges the model's schema into the schema of
a whole call: positional arguments in `args` (`prefixItems`), keyword arguments
in `kwargs`, each required parameter given exactly once, and nothing unknown.
`validate_call(catalog, call, registry)` matches positional arguments to
parameter names, validates them with the model, and names the argument in each
message, e.g. `positions[1]: 12 is greater than the maximum of 10`.

A number's `step` is not checked, since `multipleOf` on floats fails on
rounding errors. A server should validate every call it receives, even if the
client already did.

### Device paths

A device path is a top-level name followed by any number of steps:

- `.name` for a child attribute;
- `[1]` for a `DeviceVector` child;
- `['x']` for a `DeviceMap` child.

For example: `a_slits.horizontal_gap`, `panda.pcomp[1]`. Paths are checked
against this pattern before they are used, and the in-process client only
follows steps that the device tree actually has, so no user text is ever
evaluated. A path always starts from the registry key, never from an alias.

## Records

A `record` describes a dataclass parameter, so a plan can take related inputs
(e.g. a stage and its detectors) as one argument:

```python
@dataclass(frozen=True)
class FlyscanSetup:
    """Detectors and stage for a flyscan."""

    rotation: Annotated[Movable, Locatable]
    detectors: Sequence[KinetixDetector | AravisDetector]
    exposure: Annotated[float, Units("s"), Gt(0)] = 0.01


def tomo_flyscan(setup: FlyscanSetup, num_projections: int = 1800): ...
```

Each field has a `name`, `type`, `required`, `default`, `description` and
`ui`, like a parameter. Fields are always passed by keyword.

- Fields made with `field(init=False)` are left out.
- A field is required if it has neither a `default` nor a `default_factory`. A
  `default_factory`'s result is used as the default only if it can be
  represented as a value.
- Field descriptions come from `Annotated[T, Doc(...)]`, then
  `field(metadata={"description": ...})`, then the dataclass docstring's
  `Attributes` section.
- Records may nest, and may appear inside `sequence`, `optional` and `union`
  types. Devices are checked at every depth.
- `Annotated[Record, Inline()]` sets `inline`: forms show the record's fields
  on one line, each after its label, rather than as a sub-form; e.g. for a
  crop's four edges.
- The class must use the `__init__` that `@dataclass` generates, since the
  record is built from its fields as keyword arguments.

Pydantic models and `TypedDict`s can be described the same way.

### Running a plan with a record

- **In process**, a record value becomes a constructor call in the generated
  cell, e.g. `FlyscanSetup(rotation=sample_stage.rotation, detectors=[det1],
  exposure=0.02)`. The class is added to the IPython namespace under its
  qualified name if it isn't there already. Field names are checked as
  identifiers, and field values are serialized like any other value.
- **On a server**, the worker decodes `$record` and `$device` values before
  calling the plan. It only imports record classes that appear in the plan
  catalog, so a request cannot make it import anything else.

## Device registry

`devices` maps each top-level name to a device node. Nodes nest through
`children`:

| Key             | Type                  | Meaning                                                                                             |
| --------------- | --------------------- | --------------------------------------------------------------------------------------------------- |
| `classes`       | list of qualified names | Public device classes in the MRO, most derived first. Protocols and other mixins (they are in `protocols`), and classes with a [private name](#qualified-names), are left out. |
| `protocols`     | list                  | The bluesky protocols it satisfies, as checked with `isinstance` on the server.                     |
| `signal`        | bool                  | True for a signal rather than a device.                                                             |
| `name`          | string                | Its own `name`, the prefix of its data keys.                                                        |
| `description`   | string                | Docstring summary.                                                                                  |
| `connected`     | bool                  | Whether it is connected.                                                                            |
| `mock`          | bool                  | True for an ophyd-async device (or child) connected in mock mode; left out otherwise. |
| `baseline`      | bool                  | True if it is in the `baseline` of the `SupplementalData` of a `RunEngine` in the namespace; left out otherwise. Only a `RunEngine` with exactly one `SupplementalData` among its preprocessors counts. |
| `access`        | `r`, `rw`, `w`, `x`   | Signals only.                                                                                       |
| `read_format`   | `hinted`, `read`, `config`, `none` | How its parent reads it.                                                               |
| `hinted_fields` | list                  | Data keys of its hinted fields, in definition order.                                                |
| `type_arguments` | object                | Generic (qualified name) to its type arguments, for the generics it is, e.g. `bluesky.protocols.Movable: [{kind: number}]` for what `set()` accepts; a signal's from its datatype, or its data key. See [Type variables](#type-variables). |
| `datakey`       | `DataKey`             | Its own data key from `describe()`: dtype, shape, units, precision, limits, choices. event-model's `DataKey`, with any extra keys kept. |
| `index`         | `int` or `str`        | On `DeviceVector` and `DeviceMap` nodes: children are addressed as `[1]` or `['x']`.                |
| `children`      | object                | Child name (or index, as a string) to node.                                                         |
| `aliases`       | list                  | Top-level only: other names bound to the same object.                                               |
| `ui`            | UI hints              | Optional.                                                                                           |

The registry describes structure and metadata only. Live values come through
a `ReadableDeviceSource`.

See [`examples/device_registry.json`](examples/device_registry.json).

### Deltas

After the first full registry, a server sends `RegistryDelta`s. A client
applies a delta only if its `base_revision` matches the revision it holds,
and re-fetches the whole registry otherwise.

- `added` and `changed` hold whole top-level entries; `changed` replaces them.
- `removed` lists top-level names to drop.

See [`examples/registry_delta.json`](examples/registry_delta.json).

## UI hints

Any plan, parameter, field, cycler item or device node may carry a `ui`
object. Clients may ignore any of it. `Label` metadata sets `label`.

| Key        | Meaning                                                  |
| ---------- | -------------------------------------------------------- |
| `label`    | Display name, instead of one derived from `name` (or, for a cycler item, its type). |
| `group`    | Tab or section to put it in.                             |
| `order`    | Sort order within its group.                             |
| `widget`   | Preferred editor, e.g. `slider`, `spinbox`, `file`.      |
| `hidden`   | Don't show it; use the default.                          |
| `advanced` | Show it only in an "advanced" section.                   |

## Converting from the Queue Server format

Until a server provides this format, a client can convert the Queue Server's
`allowed_plans` and `allowed_devices`. Some information is lost:

| Queue Server                                          | This schema                                                              |
| ----------------------------------------------------- | ------------------------------------------------------------------------ |
| `annotation.type` string                              | Parsed into a type expression; names it doesn't know become `any`.       |
| `annotation.devices` (type name → device names)       | `device` with `classes: [type name]`. Only the class name is known, so only devices listed for it qualify. |
| `annotation.enums` (enum name → strings)              | `enum` with those choices.                                               |
| `annotation.plans`                                    | `plan` with those `names`.                                               |
| `default` (Python source)                             | Parsed with `ast.literal_eval`; left out if that fails.                  |
| `min`, `max`, `step` (strings)                        | Numbers on the `number` or `integer` type.                               |
| `kind` (`{"name", "value"}`)                          | `kind`, lower-cased.                                                     |
| `allowed_devices` `classname`, `components`           | A node with `classes: [classname]`, `protocols` from the `is_readable`, `is_movable` and `is_flyable` flags, and `children` from `components`. |

Records, type arguments, data keys, the device base classes and the other protocols
have no Queue Server equivalent.
