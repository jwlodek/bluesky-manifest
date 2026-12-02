"""Qualified names of Python objects, as written in the catalog."""

from __future__ import annotations

import re
import sys
from typing import Any

_QUALIFIED_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def qualified_name(obj: Any) -> str | None:
    """Return ``module.QualName`` of a class or function, or None if not importable.

    If a parent package re-exports ``obj`` (e.g. ``ophyd_async.core.Device``
    rather than ``ophyd_async.core._device.Device``), the shallowest such
    package is used. Only modules already in ``sys.modules`` are checked, so
    nothing is imported.
    """
    module = getattr(obj, "__module__", "") or ""
    qualname = getattr(obj, "__qualname__", "") or ""
    name = f"{module}.{qualname}"
    if not _QUALIFIED_NAME.fullmatch(name):
        return None
    if "." not in qualname:
        parts = module.split(".")
        for i in range(1, len(parts)):
            parent = sys.modules.get(".".join(parts[:i]))
            if parent is not None and getattr(parent, qualname, None) is obj:
                return f"{parent.__name__}.{qualname}"
    return name
