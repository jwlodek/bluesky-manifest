"""Find the type arguments of the generics a device is, e.g. ``Movable[float]``.

Two sources, without asking the object for anything but its type:

- its class's generic bases, e.g. ``class SimMotor(StandardMovable[float])``,
  followed through every base's own generic bases;
- for bluesky's generic protocols, which are often satisfied without being
  subclassed, the signatures of the object's implementations of the protocol's
  methods, matched against the protocol's: ``set(self, value: float)``
  implements ``Movable.set(*args: Unpack[tuple[T]])`` with ``T = float``.

An ophyd-async signal's ``SignalDatatypeT`` is set when it's made, not by its
class, so it is taken from the signal's ``datatype``. A type argument that is
still a TypeVar after these is unknown.
"""

from __future__ import annotations

import inspect
import types
import typing
from typing import Any, TypeVar

import bluesky.protocols

try:
    from ophyd_async.core import Signal, SignalDatatypeT
except ImportError:
    Signal = SignalDatatypeT = None

#: bluesky's generic runtime protocols.
GENERIC_PROTOCOLS: tuple[type, ...] = tuple(
    obj
    for obj in vars(bluesky.protocols).values()
    if isinstance(obj, type)
    and getattr(obj, "_is_runtime_protocol", False)
    and getattr(obj, "__parameters__", ())
)
#: Generic protocols whose type argument is a signal's value type.
_SIGNAL_VALUE_PROTOCOLS = frozenset(
    p
    for p in (
        bluesky.protocols.Readable,
        bluesky.protocols.Movable,
        bluesky.protocols.Locatable,
        bluesky.protocols.Subscribable,
    )
    if p in GENERIC_PROTOCOLS
)
_POSITIONAL = (
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
)


def is_free(hint: Any) -> bool:
    """Return True if ``hint`` is or contains a TypeVar."""
    return isinstance(hint, TypeVar) or bool(getattr(hint, "__parameters__", ()))


def substitute(hint: Any, mapping: dict[Any, Any]) -> Any:
    """Return ``hint`` with the TypeVars in ``mapping`` replaced."""
    if isinstance(hint, TypeVar):
        return mapping.get(hint, hint)
    params = getattr(hint, "__parameters__", ())
    if not params or not any(p in mapping for p in params):
        return hint
    try:
        return hint[tuple(mapping.get(p, p) for p in params)]
    except TypeError:
        return hint


def class_bindings(cls: type) -> tuple[dict[type, tuple[Any, ...]], dict[Any, Any]]:
    """Return the type arguments of ``cls``'s generic bases, and its TypeVars.

    The first is generic class to its arguments, the second each TypeVar of a
    generic base to what ``cls`` binds it to. Arguments may still be free.
    """
    generics: dict[type, tuple[Any, ...]] = {}
    typevars: dict[Any, Any] = {}

    def visit(current: Any, mapping: dict[Any, Any]):
        for base in getattr(current, "__orig_bases__", ()):
            origin = typing.get_origin(base) or base
            if origin in (typing.Generic, typing.Protocol) or not isinstance(
                origin, type
            ):
                continue
            args = tuple(substitute(a, mapping) for a in typing.get_args(base))
            params = getattr(origin, "__parameters__", ())
            local = dict(zip(params, args, strict=False)) if args else {}
            if args and len(args) == len(params):
                generics.setdefault(origin, args)
                for typevar, value in local.items():
                    if not is_free(value):
                        typevars.setdefault(typevar, value)
            visit(origin, local)

    visit(cls, {})
    return generics, typevars


def _hints(function: Any) -> dict[str, Any] | None:
    try:
        return typing.get_type_hints(inspect.unwrap(function))
    except Exception:
        return None


def _positional(function: Any, hints: dict[str, Any]) -> list[Any]:
    """Return the hints of ``function``'s positional parameters, without self.

    ``*args: Unpack[tuple[A, B]]`` counts as two positional parameters.
    """
    try:
        parameters = list(inspect.signature(function).parameters.values())
    except (TypeError, ValueError):
        return []
    found = []
    for p in parameters[1:]:
        hint = hints.get(p.name, Any)
        if p.kind in _POSITIONAL:
            found.append(hint)
        elif p.kind is p.VAR_POSITIONAL and typing.get_origin(hint) is typing.Unpack:
            [packed] = typing.get_args(hint)
            found += [h for h in typing.get_args(packed) if h is not Ellipsis]
    return found


def _unify(pattern: Any, hint: Any, params: tuple[Any, ...], out: dict[Any, Any]):
    """Bind ``params`` in ``pattern`` to the matching parts of ``hint``."""
    if isinstance(pattern, TypeVar):
        if pattern in params and not is_free(hint) and hint is not Any:
            out.setdefault(pattern, hint)
        return
    origin = typing.get_origin(pattern)
    if origin in (typing.Union, types.UnionType):
        for option in typing.get_args(pattern):
            _unify(option, hint, params, out)
        return
    hint_origin = typing.get_origin(hint)
    if origin is None or hint_origin is None:
        return
    same = hint_origin is origin or (
        isinstance(hint_origin, type)
        and isinstance(origin, type)
        and issubclass(hint_origin, origin)
    )
    pattern_args, hint_args = typing.get_args(pattern), typing.get_args(hint)
    if same and len(pattern_args) == len(hint_args):
        for p, h in zip(pattern_args, hint_args, strict=True):
            _unify(p, h, params, out)


def protocol_arguments(
    obj: Any, protocol: type, typevars: dict[Any, Any]
) -> tuple[Any, ...] | None:
    """Return ``protocol``'s type arguments for ``obj``, from its method signatures.

    ``typevars`` binds the TypeVars of the implementations' classes. None if
    an argument can't be found.
    """
    params = protocol.__parameters__
    found: dict[Any, Any] = {}
    for name in getattr(protocol, "__protocol_attrs__", ()):
        declared = getattr(protocol, name, None)
        implemented = getattr(type(obj), name, None)
        if not callable(declared) or not callable(implemented):
            continue
        declared_hints, implemented_hints = _hints(declared), _hints(implemented)
        if declared_hints is None or implemented_hints is None:
            continue
        implemented_hints = {
            k: substitute(v, typevars) for k, v in implemented_hints.items()
        }
        pairs = list(
            zip(
                _positional(declared, declared_hints),
                _positional(implemented, implemented_hints),
                strict=False,
            )
        )
        if "return" in declared_hints and "return" in implemented_hints:
            pairs.append((declared_hints["return"], implemented_hints["return"]))
        for pattern, hint in pairs:
            _unify(pattern, hint, params, found)
    if all(p in found for p in params):
        return tuple(found[p] for p in params)
    return None


def signal_datatype(obj: Any) -> Any:
    """Return an ophyd-async signal's ``datatype``, or None if unknown."""
    if Signal is None or not isinstance(obj, Signal):
        return None
    try:
        datatype = obj.datatype
    except Exception:
        return None
    return None if datatype is None or is_free(datatype) else datatype


def type_arguments(obj: Any) -> dict[type, tuple[Any, ...]]:
    """Return generic class to its (bound) type arguments, for ``obj``."""
    generics, typevars = class_bindings(type(obj))
    datatype = signal_datatype(obj)
    if datatype is not None:
        instance = {SignalDatatypeT: datatype}
        typevars = {**instance, **typevars}
        generics = {
            g: tuple(substitute(a, instance) for a in args)
            for g, args in generics.items()
        }
    resolved = {g: args for g, args in generics.items() if not any(map(is_free, args))}
    for protocol in GENERIC_PROTOCOLS:
        if protocol in resolved:
            continue
        try:
            satisfied = isinstance(obj, protocol)
        except Exception:
            satisfied = False
        if not satisfied:
            continue
        if args := protocol_arguments(obj, protocol, typevars):
            resolved[protocol] = args
        # ophyd-async annotates read() and locate() with a bare Reading and
        # Location, but a signal reads, sets, locates and streams its datatype.
        elif datatype is not None and protocol in _SIGNAL_VALUE_PROTOCOLS:
            resolved[protocol] = (datatype,)
    return resolved
