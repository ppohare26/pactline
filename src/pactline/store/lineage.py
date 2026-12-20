"""Asset lineage (FR-18): the edges of the Dagster asset graph, kept in `lineage_edge`.

The graph is read from the Dagster definitions themselves (pipeline assets and the dbt models
dagster-dbt builds from the manifest), so the stored lineage is exactly what runs. It is
refreshed after gold builds and by `pactline lineage refresh`. Upstream and downstream walks are
recursive queries that work on PostgreSQL and SQLite.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from pactline.config import Settings
from pactline.store.models import LineageEdge

MAX_DEPTH = 25


@dataclass(frozen=True)
class Edge:
    upstream: str
    downstream: str
    via: str  # dagster | dbt


def graph_edges(settings: Settings) -> list[Edge]:
    """Every parent -> child edge of the Dagster asset graph (needs the dbt manifest)."""
    from pactline.pipelines.definitions import build_definitions  # Dagster is heavy: import on use

    graph = build_definitions(settings).resolve_asset_graph()
    out = []
    for key in graph.get_all_asset_keys():
        child = key.to_user_string()
        for parent in graph.get(key).parent_keys:
            out.append(
                Edge(parent.to_user_string(), child, "dbt" if child.startswith("gold/") else "dagster")
            )
    return sorted(out, key=lambda e: (e.upstream, e.downstream))


def replace_edges(s: Session, edges: list[Edge]) -> int:
    at = datetime.now(UTC)
    s.execute(delete(LineageEdge))
    s.add_all(LineageEdge(upstream_asset=e.upstream, downstream_asset=e.downstream, via=e.via, updated_at=at)
              for e in edges)  # fmt: skip
    s.flush()
    return len(edges)


def stored_edges(s: Session) -> list[Edge]:
    rows = s.scalars(select(LineageEdge).order_by(LineageEdge.upstream_asset, LineageEdge.downstream_asset))
    return [Edge(r.upstream_asset, r.downstream_asset, r.via) for r in rows]


def assets(s: Session) -> set[str]:
    return {e.upstream for e in stored_edges(s)} | {e.downstream for e in stored_edges(s)}


_WALK = """
WITH RECURSIVE walk(asset, depth) AS (
    SELECT {next}, 1 FROM lineage_edge WHERE {this} = :asset
    UNION
    SELECT e.{next}, w.depth + 1 FROM lineage_edge e JOIN walk w ON e.{this} = w.asset
    WHERE w.depth < :max_depth
)
SELECT asset, min(depth) FROM walk GROUP BY asset ORDER BY 2, 1
"""


def walk(s: Session, asset: str, direction: str) -> list[tuple[str, int]]:
    """Assets `direction` (upstream | downstream) of `asset`, with their distance."""
    if direction == "downstream":
        sql = _WALK.format(next="downstream_asset", this="upstream_asset")
    elif direction == "upstream":
        sql = _WALK.format(next="upstream_asset", this="downstream_asset")
    else:
        raise ValueError(f"direction must be upstream or downstream, not {direction!r}")
    rows = s.execute(text(sql), {"asset": asset, "max_depth": MAX_DEPTH})
    return [(str(a), int(d)) for a, d in rows]
