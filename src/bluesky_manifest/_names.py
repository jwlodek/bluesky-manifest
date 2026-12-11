"""Qualified names of Python objects, as written in the catalog."""

from __future__ import annotations

import re
import sys
from typing import Any, TypeGuard

_QUALIFIED_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def qualified_name(obj: Any) -> str | None:
    """Return ``module.QualName`` of a class or function, or None if not importable.

    If a parent package re-exports ``obj`` (e.g. ``ophyd_async.core.Device``
    rather than ``ophyd_async.core._device.Device``), the shallowest such
    package is used. A nested class follows its outer class's re-export, e.g.
    ``pkg.Outer.Inner`` for ``pkg._impl.Outer.Inner``. Only modules already in
    ``sys.modules`` are checked, so nothing is imported.
    """
    module = getattr(obj, "__module__", "") or ""
    qualname = getattr(obj, "__qualname__", "") or ""
    name = f"{module}.{qualname}"
    if not _QUALIFIED_NAME.fullmatch(name):
        return None
    parts = module.split(".")
    for i in range(1, len(parts)):
        found: Any = sys.modules.get(".".join(parts[:i]))
        for attribute in qualname.split("."):
            found = getattr(found, attribute, None)
        if found is obj:
            return f"{'.'.join(parts[:i])}.{qualname}"
    return name


def is_public(name: str | None) -> TypeGuard[str]:
    """Return True if qualified ``name`` has no private (``_``-prefixed) part.

    Dunder parts, e.g. ``__main__``, don't count as private.
    """
    return name is not None and not any(
        part.startswith("_") and not (part.startswith("__") and part.endswith("__"))
        for part in name.split(".")
    )
