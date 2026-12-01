#!/usr/bin/env python3
"""Small compatibility helpers shared by deterministic TEKEL test suites."""
from __future__ import annotations

from typing import Any, Dict, cast


def endpoint_json(app_module: Any, path: str) -> Dict[str, Any]:
    """Execute one Flask endpoint under real Flask or the dependency stub.

    Real Flask handlers return ``Response`` objects and require an application
    context. The historical fallback stub stores plain route callables and
    returns dictionaries. Tests must exercise the runtime actually installed,
    without accidentally asserting the behavior of only one of those modes.
    """
    flask_app = app_module.app
    test_client_factory = getattr(flask_app, "test_client", None)
    if callable(test_client_factory):
        with cast(Any, test_client_factory)() as client:
            response = client.get(path)
            assert response.status_code == 200, (path, response.status_code, response.get_data(as_text=True))
            payload = response.get_json()
    else:
        routes = getattr(flask_app, "routes", {})
        assert path in routes, path
        payload = routes[path]()
    assert isinstance(payload, dict), (path, type(payload).__name__)
    return payload
