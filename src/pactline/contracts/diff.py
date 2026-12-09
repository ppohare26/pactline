"""Breaking-change classification between two versions of a contract (FR-03).

Every change found is listed with its BC number from docs/contracts.md#breaking-change-rules. The
overall verdict is the most severe change. When a change cannot be proven safe it is classified as
breaking and the message says why: the gate must never wave through a change it does not
understand.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pactline.contracts.models import OPERATORS, Contract, Property, QualityRule, SchemaObject, Severity
from pactline.contracts.registry import RegistryError, parse_semver
from pactline.contracts.types import UnsupportedTypeError, is_compatible, is_widening_logical, resolve

DOC_KEYS = frozenset(
    {"description", "examples", "tags", "name", "businessName", "authoritativeDefinitions",
     "classification", "criticalDataElement", "team", "support", "domain", "contractCreatedTs",
     "dataGranularityDescription", "transformDescription", "dimension", "businessImpact", "status",
     "servers", "slaDefaultElement", "price", "roles", "label"}
)  # fmt: skip
_HANDLED_PROPERTY_KEYS = frozenset(
    {"name", "logicalType", "physicalType", "required", "unique", "primaryKey", "primaryKeyPosition",
     "logicalTypeOptions", "enum", "relationships", "customProperties"}
)  # fmt: skip
_TIME_UNITS = {
    "m": 1 / 60,
    "min": 1 / 60,
    "h": 1.0,
    "hr": 1.0,
    "hours": 1.0,
    "d": 24.0,
    "day": 24.0,
    "days": 24.0,
}


@dataclass(frozen=True)
class Change:
    bc: str
    breaking: bool
    path: str
    message: str
    warning: bool = False  # non-breaking, but consumers may need to act (BC-11, BC-12, BC-13)

    @property
    def label(self) -> str:
        if self.breaking:
            return "breaking"
        return "non-breaking (warning)" if self.warning else "non-breaking"


@dataclass
class DiffReport:
    old_version: str
    new_version: str
    changes: list[Change] = field(default_factory=list)

    @property
    def breaking(self) -> bool:
        return any(c.breaking for c in self.changes)

    @property
    def verdict(self) -> str:
        if self.breaking:
            return "breaking"
        return "non-breaking" if self.changes else "no changes"

    @property
    def version_problem(self) -> str | None:
        """Why the version bump does not match the verdict, or None if it does."""
        try:
            old, new = parse_semver(self.old_version), parse_semver(self.new_version)
        except RegistryError as exc:
            return str(exc)
        if self.breaking and new[0] <= old[0]:
            return f"breaking changes need a major version bump ({self.old_version} -> {self.new_version})"
        if self.changes and new <= old:
            return f"changes need a newer version ({self.old_version} -> {self.new_version})"
        return None


def _breaking(bc: str, path: str, msg: str) -> Change:
    return Change(bc, True, path, msg)


def _safe(bc: str, path: str, msg: str, warning: bool = False) -> Change:
    return Change(bc, False, path, msg, warning)


# ---------------------------------------------------------------- bounds and intervals
Bound = tuple[float, bool]  # (value, exclusive)


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan  # dates/timestamps: compared as strings below


def _lower(opts: Mapping[str, Any]) -> tuple[Any, bool] | None:
    if "exclusiveMinimum" in opts:
        return opts["exclusiveMinimum"], True
    if "minimum" in opts:
        return opts["minimum"], False
    return None


def _upper(opts: Mapping[str, Any]) -> tuple[Any, bool] | None:
    if "exclusiveMaximum" in opts:
        return opts["exclusiveMaximum"], True
    if "maximum" in opts:
        return opts["maximum"], False
    return None


def _cmp(a: Any, b: Any) -> int:
    na, nb = _num(a), _num(b)
    if not (math.isnan(na) or math.isnan(nb)):
        return (na > nb) - (na < nb)
    sa, sb = str(a), str(b)
    return (sa > sb) - (sa < sb)


def _bound_change(old: tuple[Any, bool] | None, new: tuple[Any, bool] | None, lower: bool) -> int:
    """+1 if the bound got tighter, -1 if looser, 0 if unchanged."""
    if old == new:
        return 0
    if old is None:
        return 1
    if new is None:
        return -1
    c = _cmp(new[0], old[0])
    if c == 0:
        return 1 if new[1] and not old[1] else -1
    return c if lower else -c


Interval = tuple[float, bool, float, bool]  # lo, lo_inclusive, hi, hi_inclusive


def _interval(rule: QualityRule) -> Interval | None:
    if rule.operator is None:
        return None
    op, v = rule.operator
    inf = math.inf
    match op:
        case "mustBe":
            return (_num(v), True, _num(v), True)
        case "mustBeGreaterThan":
            return (_num(v), False, inf, False)
        case "mustBeGreaterOrEqualTo":
            return (_num(v), True, inf, False)
        case "mustBeLessThan":
            return (-inf, False, _num(v), False)
        case "mustBeLessOrEqualTo":
            return (-inf, False, _num(v), True)
        case "mustBeBetween":
            return (_num(v[0]), True, _num(v[1]), True)
    return None


def _subset(a: Interval, b: Interval) -> bool:
    lo_ok = a[0] > b[0] or (a[0] == b[0] and (b[1] or not a[1]))
    hi_ok = a[2] < b[2] or (a[2] == b[2] and (b[3] or not a[3]))
    return lo_ok and hi_ok


# ---------------------------------------------------------------- properties
def _type_changes(path: str, old: Property, new: Property) -> list[Change]:
    """At most one change: BC-03 if the physical or logical type narrowed or changed, else BC-11."""
    try:
        ot, nt = resolve(old.physical_type, old.logical_type), resolve(new.physical_type, new.logical_type)
    except UnsupportedTypeError as exc:
        return [_breaking("BC-03", path, f"type cannot be compared ({exc})")]
    if ot == nt and old.logical_type == new.logical_type:
        return []
    physical_ok = is_compatible(ot, nt)
    logical_ok = old.logical_type == new.logical_type or bool(
        is_widening_logical(old.logical_type, new.logical_type)
    )
    what = f"{old.logical_type}/{ot} -> {new.logical_type}/{nt}"
    if physical_ok and logical_ok:
        return [_safe("BC-11", path, f"type widened {what}", warning=True)]
    return [_breaking("BC-03", path, f"type narrowed or changed {what}")]


def _constraint_changes(path: str, old: Property, new: Property) -> list[Change]:
    out: list[Change] = []
    if old.required != new.required:
        if new.required:
            out.append(_breaking("BC-04", path, "optional -> required"))
        else:
            out.append(_safe("BC-12", path, "required -> optional; consumers may now see NULLs", True))
    if old.enum != new.enum:
        if old.enum is None:
            out.append(_breaking("BC-05", path, "enum constraint added"))
        elif new.enum is None:
            out.append(_safe("BC-14", path, "enum constraint removed"))
        else:
            removed = sorted(set(old.enum) - set(new.enum))
            added = sorted(set(new.enum) - set(old.enum))
            if removed:
                out.append(_breaking("BC-05", path, f"enum values removed: {removed}"))
            if added:
                out.append(_safe("BC-13", path, f"enum values added: {added}", True))
    for label, lower in (("lower bound", True), ("upper bound", False)):
        get = _lower if lower else _upper
        d = _bound_change(get(old.options), get(new.options), lower)
        if d > 0:
            out.append(
                _breaking("BC-06", path, f"{label} tightened {get(old.options)} -> {get(new.options)}")
            )
        elif d < 0:
            out.append(_safe("BC-14", path, f"{label} loosened {get(old.options)} -> {get(new.options)}"))
    op, np_ = old.options.get("pattern"), new.options.get("pattern")
    if op != np_:
        if np_ is None:
            out.append(_safe("BC-14", path, "pattern removed"))
        else:
            out.append(
                _breaking("BC-06", path, "pattern added or changed (a looser pattern cannot be proven)")
            )
    for key, tighter_if_up in (("minLength", True), ("maxLength", False)):
        o, n = old.options.get(key), new.options.get(key)
        if o != n:
            up = (
                (n is not None and (o is None or n > o))
                if tighter_if_up
                else (o is None or (n is not None and n < o))
            )
            if up:
                out.append(_breaking("BC-06", path, f"{key} tightened {o} -> {n}"))
            else:
                out.append(_safe("BC-14", path, f"{key} loosened {o} -> {n}"))
    if old.unique != new.unique:
        out.append(
            _breaking("BC-06", path, "unique added") if new.unique else _safe("BC-14", path, "unique removed")
        )
    if old.relationships != new.relationships:
        added = sorted(set(new.relationships) - set(old.relationships))
        if added:
            out.append(_breaking("BC-08", path, f"relationship (error rule) added: {added}"))
        if set(old.relationships) - set(new.relationships):
            out.append(_safe("BC-14", path, "relationship removed"))
    if old.severity != new.severity:
        if new.severity is Severity.ERROR:
            out.append(_breaking("BC-08", path, f"implicit rules raised to error (from {old.severity})"))
        else:
            out.append(_safe("BC-14", path, f"implicit rules lowered to {new.severity}"))
    return out


def _property_changes(oname: str, old: Property, new: Property) -> list[Change]:
    path = f"{oname}.{old.name}"
    out = _type_changes(path, old, new) + _constraint_changes(path, old, new)
    other = {k for k in set(old.raw) | set(new.raw) if old.raw.get(k) != new.raw.get(k)}
    other -= _HANDLED_PROPERTY_KEYS
    for key in sorted(other):
        if key in DOC_KEYS:
            out.append(_safe("BC-16", path, f"{key} changed"))
        else:
            out.append(_safe("UNCLASSIFIED", path, f"{key} changed; not covered by the BC table", True))
    custom_old = {c.get("property"): c.get("value") for c in old.raw.get("customProperties", [])}
    custom_new = {c.get("property"): c.get("value") for c in new.raw.get("customProperties", [])}
    for key in sorted(set(custom_old) | set(custom_new)):
        if key != "pactlineSeverity" and custom_old.get(key) != custom_new.get(key):
            out.append(_safe("BC-16", path, f"customProperties.{key} changed"))
    return out


def _same_definition(a: Property, b: Property) -> bool:
    strip = {"name", "description", "examples"}
    return {k: v for k, v in a.raw.items() if k not in strip} == {
        k: v for k, v in b.raw.items() if k not in strip
    }


# ---------------------------------------------------------------- quality rules
def _rule_changes(oname: str, old: QualityRule | None, new: QualityRule | None) -> list[Change]:
    if old is None:
        if new is None:
            raise ValueError("a rule diff needs at least one side")
        path = f"{oname}/quality/{new.id}"
        if new.type == "text":
            return [_safe("BC-16", path, "text rule added (documentation only)")]
        if new.severity is Severity.ERROR:
            return [_breaking("BC-08", path, "error-severity rule added")]
        return [_safe("BC-15", path, f"{new.severity} rule added")]
    path = f"{oname}/quality/{old.id}"
    if new is None:
        return [_safe("BC-14", path, "rule removed")]
    if old.severity != new.severity:
        if new.severity is Severity.ERROR:
            return [_breaking("BC-08", path, f"severity raised {old.severity} -> error")]
        if old.severity is Severity.ERROR:
            return [_safe("BC-14", path, f"severity lowered error -> {new.severity}")]
        return [_safe("BC-15", path, f"severity changed {old.severity} -> {new.severity}")]
    semantic = {k for k in set(old.raw) | set(new.raw) if old.raw.get(k) != new.raw.get(k)} - DOC_KEYS
    if not semantic:
        return [_safe("BC-16", path, "description or metadata changed")] if old.raw != new.raw else []
    if new.severity is not Severity.ERROR:
        return [_safe("BC-15", path, f"{new.severity} rule changed")]
    oi, ni = _interval(old), _interval(new)
    only_threshold = semantic <= set(OPERATORS)
    bc = "BC-07" if new.metric == "rowCount" else "BC-06"
    if only_threshold and oi and ni:
        if _subset(oi, ni):
            return [_safe("BC-14", path, f"threshold loosened {old.operator} -> {new.operator}")]
        return [_breaking(bc, path, f"threshold tightened or moved {old.operator} -> {new.operator}")]
    return [
        _breaking(
            "BC-08",
            path,
            f"error rule changed ({', '.join(sorted(semantic))}); cannot prove it is not stricter",
        )
    ]


# ---------------------------------------------------------------- objects and contract
def _object_changes(old: SchemaObject, new: SchemaObject) -> list[Change]:
    out: list[Change] = []
    on, nn = old.name, new.name
    old_cols, new_cols = {p.name: p for p in old.properties}, {p.name: p for p in new.properties}
    removed = [c for c in old_cols if c not in new_cols]
    added = [c for c in new_cols if c not in old_cols]
    for r in removed:
        twin = next((a for a in added if _same_definition(old_cols[r], new_cols[a])), None)
        if twin:
            added.remove(twin)
            out.append(_breaking("BC-02", f"{on}.{r}", f"column renamed to {twin!r}"))
        else:
            out.append(_breaking("BC-01", f"{on}.{r}", "column removed"))
    for a in added:
        if new_cols[a].required:
            out.append(
                _breaking("BC-17", f"{nn}.{a}", "required column added; producers without it are rejected")
            )
        else:
            out.append(_safe("BC-10", f"{nn}.{a}", "optional column added"))
    for name in (c for c in old_cols if c in new_cols):
        out.extend(_property_changes(on, old_cols[name], new_cols[name]))
    if old.primary_key != new.primary_key:
        out.append(
            _breaking("BC-09", on, f"primary key changed {list(old.primary_key)} -> {list(new.primary_key)}")
        )
    old_rules, new_rules = {q.id: q for q in old.quality}, {q.id: q for q in new.quality}
    for rid in list(old_rules) + [r for r in new_rules if r not in old_rules]:
        out.extend(_rule_changes(on, old_rules.get(rid), new_rules.get(rid)))
    return out


def _hours(value: Any, unit: str | None) -> float | None:
    factor = _TIME_UNITS.get((unit or "").lower())
    num = _num(value)
    return None if factor is None or math.isnan(num) else num * factor


def _sla_changes(old: Contract, new: Contract) -> list[Change]:
    out: list[Change] = []
    o = {s.id or s.property: s for s in old.sla}
    n = {s.id or s.property: s for s in new.sla}
    for key in sorted(set(o) | set(n)):
        a, b = o.get(key), n.get(key)
        path = f"slaProperties/{key}"
        if a is None:
            out.append(_breaking("BC-07", path, "SLA added"))
        elif b is None:
            out.append(_safe("BC-14", path, "SLA removed"))
        elif (a.value, a.unit, a.property, a.element) != (b.value, b.unit, b.property, b.element):
            ha, hb = _hours(a.value, a.unit), _hours(b.value, b.unit)
            if ha is not None and hb is not None and a.property == b.property and a.element == b.element:
                if hb < ha:
                    out.append(
                        _breaking("BC-07", path, f"SLA tightened {a.value}{a.unit} -> {b.value}{b.unit}")
                    )
                elif hb > ha:
                    out.append(_safe("BC-14", path, f"SLA loosened {a.value}{a.unit} -> {b.value}{b.unit}"))
            else:
                out.append(_breaking("BC-07", path, "SLA changed in a way that cannot be compared"))
    return out


def diff_contracts(old: Contract, new: Contract) -> DiffReport:
    report = DiffReport(old.version, new.version)
    if old.id != new.id:
        report.changes.append(_breaking("BC-09", "id", f"contract id changed {old.id} -> {new.id}"))
    old_objs, new_objs = {o.name: o for o in old.objects}, {o.name: o for o in new.objects}
    for name, obj in old_objs.items():
        if name not in new_objs:
            report.changes.extend(
                _breaking("BC-01", f"{name}.{c}", "object removed") for c in obj.column_names
            )
        else:
            report.changes.extend(_object_changes(obj, new_objs[name]))
    for name in new_objs.keys() - old_objs.keys():
        report.changes.append(_safe("BC-10", name, "object added"))
    report.changes.extend(_sla_changes(old, new))
    for key in sorted(set(old.raw) | set(new.raw)):
        if key in DOC_KEYS and old.raw.get(key) != new.raw.get(key):
            report.changes.append(_safe("BC-16", key, f"{key} changed"))
    custom_keys = set(old.custom) | set(new.custom)
    for key in sorted(custom_keys):
        if old.custom.get(key) != new.custom.get(key):
            if key == "schemaFailureMode":
                report.changes.append(
                    _breaking("BC-08", f"customProperties.{key}", "schema failure handling changed")
                )
            else:
                report.changes.append(_safe("BC-16", f"customProperties.{key}", f"{key} changed"))
    return report
