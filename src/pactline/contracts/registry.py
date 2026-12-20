"""Contract versioning rules (FR-02) and the Stage 3 file-backed registry. The registry in the
metadata store (`pactline.store.registry`, Stage 6) uses the same version rules.

Layout: `<root>/<contract id>/<version>.json`, each holding the canonical document and its
SHA-256 checksum. A registered version is immutable: registering it again with identical content
is a no-op; with different content it is refused. New versions must be greater than the latest.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pactline.contracts.loader import ContractError, validate_document
from pactline.contracts.models import Contract

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class RegistryError(Exception):
    pass


def parse_semver(version: str) -> tuple[int, int, int]:
    m = SEMVER.match(version)
    if not m:
        raise RegistryError(f"version {version!r} is not MAJOR.MINOR.PATCH")
    return int(m[1]), int(m[2]), int(m[3])


@dataclass(frozen=True)
class RegisteredVersion:
    contract_id: str
    version: str
    checksum: str
    registered_at: str
    created: bool  # False when the call was an idempotent repeat


class ContractRegistry:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, contract_id: str) -> Path:
        if not _SAFE_ID.match(contract_id):
            raise RegistryError(f"contract id {contract_id!r} cannot be used as a registry key")
        return self.root / contract_id

    def versions(self, contract_id: str) -> list[str]:
        d = self._dir(contract_id)
        if not d.is_dir():
            return []
        found = [p.stem for p in d.glob("*.json") if SEMVER.match(p.stem)]
        return sorted(found, key=parse_semver)

    def _read(self, contract_id: str, version: str) -> dict[str, Any]:
        path = self._dir(contract_id) / f"{version}.json"
        if not path.is_file():
            raise RegistryError(f"{contract_id} {version} is not registered")
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def get(self, contract_id: str, version: str) -> Contract:
        data = self._read(contract_id, version)
        report = validate_document(data["document"], f"registry:{contract_id}@{version}")
        if report.contract is None:
            raise ContractError(report.source, report.problems)
        if report.contract.checksum != data["checksum"]:
            raise RegistryError(f"{contract_id} {version}: stored checksum does not match content")
        return report.contract

    def register(self, contract: Contract) -> RegisteredVersion:
        parse_semver(contract.version)
        d = self._dir(contract.id)
        path = d / f"{contract.version}.json"
        if path.exists():
            existing = self._read(contract.id, contract.version)
            if existing["checksum"] != contract.checksum:
                raise RegistryError(
                    f"{contract.id} {contract.version} is already registered with different content; "
                    "registered versions are immutable, so publish a new version"
                )
            return RegisteredVersion(
                contract.id, contract.version, contract.checksum, existing["registered_at"], False
            )
        known = self.versions(contract.id)
        if known and parse_semver(contract.version) <= parse_semver(known[-1]):
            raise RegistryError(
                f"{contract.id} {contract.version} is not newer than the latest registered {known[-1]}"
            )
        now = datetime.now(UTC).isoformat()
        payload = {
            "contract_id": contract.id,
            "version": contract.version,
            "checksum": contract.checksum,
            "registered_at": now,
            "document": contract.raw,
        }
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, sort_keys=True, indent=1, default=str)
        Path(tmp).replace(path)  # atomic: a reader never sees a half-written version
        return RegisteredVersion(contract.id, contract.version, contract.checksum, now, True)
