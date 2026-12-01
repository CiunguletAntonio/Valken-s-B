"""Pytest safety boundary: never let tests write into distributable/live runtime state."""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_PYTEST_RUNTIME_DIR = tempfile.mkdtemp(prefix="tekel_pytest_runtime_")
os.environ["BOTAFIN_RUNTIME_DIR"] = _PYTEST_RUNTIME_DIR
os.environ["BOTAFIN_TEST_RUNTIME"] = "1"
os.environ["BINANCE_TRADING_ENABLED"] = "0"
os.environ["BOTAFIN_LIVE_CONFIRMATION"] = ""
os.environ["BOTAFIN_PAPER_TRADING_ENABLED"] = "0"
os.environ["BINANCE_API_KEY"] = ""
os.environ["BINANCE_API_SECRET"] = ""
os.environ["BOTAFIN_ASYNC_LOGGING"] = "0"


def _cleanup() -> None:
    shutil.rmtree(_PYTEST_RUNTIME_DIR, ignore_errors=True)


atexit.register(_cleanup)
