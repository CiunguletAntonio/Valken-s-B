"""Capture rendered HTML and actual API responses in an isolated test runtime."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def capture(flask_app: Any) -> dict[str, Any]:
    client = flask_app.test_client()
    home = client.get("/")
    overview = client.get("/api/ui/overview")
    health = client.get("/api/health")
    if any(r.status_code != 200 for r in (home, overview, health)):
        raise RuntimeError("ui_fixture_endpoint_failed")
    return {"html": home.get_data(as_text=True), "overview": overview.get_json(), "health": health.get_json()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="audit/ui_runtime_fixture.json")
    args = parser.parse_args()
    import conftest  # noqa: F401: blank credentials, disposable runtime, no server
    import app
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(capture(app.app), ensure_ascii=False), encoding="utf-8")
    output.chmod(0o600)


if __name__ == "__main__":
    main()
