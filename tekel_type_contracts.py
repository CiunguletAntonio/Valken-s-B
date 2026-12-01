#!/usr/bin/env python3
"""Runtime-safe normalization for untrusted JSON/state payloads.

Binance responses, persisted state and research journals are decoded as dynamic
objects.  Call sites must never assume that a nested value is a mapping or a
list merely because the parent key exists.  These helpers preserve valid
containers, reject incompatible values and make that contract explicit to both
the runtime and the static type checker.
"""
from __future__ import annotations

from typing import Any, Dict, List, cast


def dict_or_empty(value: Any) -> Dict[str, Any]:
    """Return the original string-keyed dict or a new empty dict."""
    if not isinstance(value, dict):
        return {}
    return cast(Dict[str, Any], value)


def list_or_empty(value: Any) -> List[Any]:
    """Return the original list or a new empty list."""
    if not isinstance(value, list):
        return []
    return cast(List[Any], value)


def dict_list_or_empty(value: Any) -> List[Dict[str, Any]]:
    """Return only mapping rows from a dynamic list.

    Invalid rows are discarded instead of being dereferenced later.  This is
    intentionally defensive for partially written or legacy state payloads.
    """
    return [dict_or_empty(item) for item in list_or_empty(value) if isinstance(item, dict)]
