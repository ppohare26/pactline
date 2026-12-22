"""Pactline: contract-driven data reliability."""

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def _version() -> str:
    try:
        return version("pactline")
    except PackageNotFoundError:
        # Run from a source tree without installing (the hosted demo, D-053): read pyproject.toml.
        try:
            meta = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())
            return str(meta["project"]["version"])
        except (OSError, KeyError, tomllib.TOMLDecodeError):
            return "0.0.0+unknown"


__version__ = _version()

__all__ = ["__version__"]
