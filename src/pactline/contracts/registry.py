"""Contract version rules (FR-02), shared by the registry in the metadata store
(`pactline.store.registry`), the diff and the API. A version is MAJOR.MINOR.PATCH; a registered
version is immutable, and a new one must be greater than the latest.
"""

from __future__ import annotations

import re

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


class RegistryError(Exception):
    pass


def parse_semver(version: str) -> tuple[int, int, int]:
    m = SEMVER.match(version)
    if not m:
        raise RegistryError(f"version {version!r} is not MAJOR.MINOR.PATCH")
    return int(m[1]), int(m[2]), int(m[3])
