"""Card sources. Gems searches one source per process, chosen by GEMS_SOURCE.

GEMS_SOURCE is either a name registered below ("chub", the default) or the
import path of your own adapter, "package.module:ClassName", so a private
adapter can live outside this repository.
"""

from __future__ import annotations

import importlib

from .base import COUNT_KEYS, REQUIRED_KEYS, Query, Signals, Source
from .chub import ChubSource

SOURCES = {ChubSource.name: ChubSource}


def load(name, gate):
    """Build the adapter named by GEMS_SOURCE around the given upstream gate."""
    name = (name or "chub").strip()
    if ":" in name:
        module, _, attr = name.partition(":")
        cls = getattr(importlib.import_module(module), attr)
    elif name in SOURCES:
        cls = SOURCES[name]
    else:
        raise ValueError(f"Unknown GEMS_SOURCE {name!r}; known: {', '.join(SOURCES)}")
    if not (isinstance(cls, type) and issubclass(cls, Source)):
        raise TypeError(f"{name} is not a sources.Source subclass")
    source = cls(gate)
    source.signals  # fail at startup, not mid-search, on a source Gems cannot score
    return source


__all__ = ["COUNT_KEYS", "REQUIRED_KEYS", "Query", "Signals", "Source", "SOURCES", "load"]
