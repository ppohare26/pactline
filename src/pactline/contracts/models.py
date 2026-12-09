"""Typed, read-only views over a validated ODCS contract.

The raw YAML document stays the source of truth (it is what gets checksummed and stored). These
classes give the engine and the diff a stable, typed surface so they never index raw dicts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

OPERATORS = (
    "mustBe",
    "mustNotBe",
    "mustBeGreaterThan",
    "mustBeGreaterOrEqualTo",
    "mustBeLessThan",
    "mustBeLessOrEqualTo",
    "mustBeBetween",
    "mustNotBeBetween",
)


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class SchemaFailureMode(StrEnum):
    BLOCK_BATCH = "blockBatch"
    QUARANTINE_ALL = "quarantineAll"


def _custom(props: list[dict[str, Any]] | None, name: str) -> Any:
    for cp in props or []:
        if cp.get("property") == name:
            return cp.get("value")
    return None


@dataclass(frozen=True)
class Property:
    name: str
    logical_type: str | None
    physical_type: str | None
    required: bool
    unique: bool
    primary_key_position: int | None
    options: Mapping[str, Any]
    enum: tuple[str, ...] | None
    relationships: tuple[str, ...]
    severity: Severity
    varying_by_design: bool | None
    raw: Mapping[str, Any] = field(repr=False)

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> Property:
        custom = raw.get("customProperties")
        enum = raw.get("enum")
        sev = _custom(custom, "pactlineSeverity")
        pk = raw.get("primaryKeyPosition") if raw.get("primaryKey") else None
        return cls(
            name=raw["name"],
            logical_type=raw.get("logicalType"),
            physical_type=raw.get("physicalType"),
            required=bool(raw.get("required", False)),
            unique=bool(raw.get("unique", False)),
            primary_key_position=pk,
            options=dict(raw.get("logicalTypeOptions") or {}),
            enum=tuple(str(e["value"]) for e in enum) if enum else None,
            relationships=tuple(r["to"] for r in raw.get("relationships", []) if "to" in r),
            severity=Severity(sev) if sev else Severity.ERROR,
            varying_by_design=_custom(custom, "varyingByDesign"),
            raw=raw,
        )


@dataclass(frozen=True)
class QualityRule:
    id: str
    type: str
    severity: Severity
    name: str | None
    dimension: str | None
    metric: str | None
    query: str | None
    engine: str | None
    implementation: Mapping[str, Any] | None
    arguments: Mapping[str, Any]
    unit: str | None
    operator: tuple[str, Any] | None
    raw: Mapping[str, Any] = field(repr=False)

    @property
    def is_pactline(self) -> bool:
        return self.type == "custom" and self.engine == "pactline"

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> QualityRule:
        op = next(((k, raw[k]) for k in OPERATORS if k in raw), None)
        return cls(
            id=raw["id"],
            type=raw.get("type", "library"),
            severity=Severity(raw["severity"]),
            name=raw.get("name"),
            dimension=raw.get("dimension"),
            metric=raw.get("metric"),
            query=raw.get("query"),
            engine=raw.get("engine"),
            implementation=raw.get("implementation"),
            arguments=dict(raw.get("arguments") or {}),
            unit=raw.get("unit"),
            operator=op,
            raw=raw,
        )


@dataclass(frozen=True)
class SchemaObject:
    name: str
    physical_name: str
    properties: tuple[Property, ...]
    quality: tuple[QualityRule, ...]

    def get_property(self, name: str) -> Property:
        for p in self.properties:
            if p.name == name:
                return p
        raise KeyError(name)

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(p.name for p in self.properties)

    @property
    def primary_key(self) -> tuple[str, ...]:
        keyed = [p for p in self.properties if p.primary_key_position is not None]
        return tuple(p.name for p in sorted(keyed, key=lambda p: p.primary_key_position or 0))

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> SchemaObject:
        return cls(
            name=raw["name"],
            physical_name=raw.get("physicalName", raw["name"]),
            properties=tuple(Property.from_raw(p) for p in raw.get("properties", [])),
            quality=tuple(QualityRule.from_raw(q) for q in raw.get("quality", [])),
        )


@dataclass(frozen=True)
class SlaProperty:
    id: str | None
    property: str
    value: Any
    unit: str | None
    element: str | None


@dataclass(frozen=True)
class Contract:
    id: str
    version: str
    api_version: str
    status: str
    objects: tuple[SchemaObject, ...]
    sla: tuple[SlaProperty, ...]
    custom: Mapping[str, Any]
    checksum: str
    raw: Mapping[str, Any] = field(repr=False)
    source: Path | None = None

    def object(self, name: str | None = None) -> SchemaObject:
        """Return the named schema object, or the only one when `name` is None."""
        if name is None:
            if len(self.objects) != 1:
                raise KeyError(f"contract {self.id} has {len(self.objects)} objects; name one")
            return self.objects[0]
        for o in self.objects:
            if o.name == name:
                return o
        raise KeyError(name)

    @property
    def schema_failure_mode(self) -> SchemaFailureMode:
        value = self.custom.get("schemaFailureMode")
        return SchemaFailureMode(value) if value else SchemaFailureMode.BLOCK_BATCH

    @classmethod
    def from_raw(cls, raw: dict[str, Any], checksum: str, source: Path | None = None) -> Contract:
        custom = {cp["property"]: cp.get("value") for cp in raw.get("customProperties", [])}
        return cls(
            id=raw["id"],
            version=raw["version"],
            api_version=raw["apiVersion"],
            status=raw["status"],
            objects=tuple(SchemaObject.from_raw(o) for o in raw.get("schema", [])),
            sla=tuple(
                SlaProperty(s.get("id"), s["property"], s["value"], s.get("unit"), s.get("element"))
                for s in raw.get("slaProperties", [])
            ),
            custom=custom,
            checksum=checksum,
            raw=raw,
            source=source,
        )
