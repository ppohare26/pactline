"""Shared fixtures for the Streamlit page tests."""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _restore_main_module() -> Iterator[None]:
    """AppTest runs each script as `__main__` and leaves it there. A later `spawn` child process
    then re-runs that temporary script as its main module and dies (D-034), so put it back."""
    main = sys.modules["__main__"]
    yield
    sys.modules["__main__"] = main
