"""Stage 1: DuckDB hard filter for the site-grid triage funnel.

Runs entirely in an in-memory DuckDB database - no network, no LLM. A parcel
survives only when it has at least 10.0 acres, at most 36 months of lease
term remaining, and is within 3.0 miles of a substation. This stage runs
before any model call so the expensive stage only ever sees viable parcels.
"""

from __future__ import annotations

from collections.abc import Iterable

import duckdb

from site_triage.models.triage_schemas import (
    MAX_DISTANCE_TO_SUBSTATION_MILES,
    MAX_LEASE_EXPIRATION_MONTHS,
    MIN_ACREAGE,
    ParcelInput,
)

__all__ = ["HARD_FILTER_SQL", "hard_filter_parcels"]

#: The Stage 1 gate, parameterized in threshold order:
#: (MIN_ACREAGE, MAX_LEASE_EXPIRATION_MONTHS, MAX_DISTANCE_TO_SUBSTATION_MILES).
HARD_FILTER_SQL = """
    SELECT parcel_id
    FROM parcels
    WHERE acreage >= ?
      AND lease_expiration_months <= ?
      AND distance_to_substation_miles <= ?
    ORDER BY parcel_id
"""

_CREATE_TABLE_SQL = """
    CREATE TABLE parcels (
        parcel_id VARCHAR NOT NULL,
        acreage DECIMAL(38, 18) NOT NULL,
        lease_expiration_months INTEGER NOT NULL,
        distance_to_substation_miles DECIMAL(38, 18) NOT NULL
    )
"""


def hard_filter_parcels(parcels: Iterable[ParcelInput]) -> list[ParcelInput]:
    """Return the parcels that pass the Stage 1 hard filters, in input order.

    Thresholds are inclusive at the boundary (10.0 acres, 36 months, 3.0
    miles). Duplicate parcel ids are rejected because a parcel id must map
    to exactly one site.
    """
    parcel_list = list(parcels)
    if not parcel_list:
        return []

    seen: set[str] = set()
    for parcel in parcel_list:
        if parcel.parcel_id in seen:
            raise ValueError(f"duplicate parcel id {parcel.parcel_id!r}")
        seen.add(parcel.parcel_id)

    connection = duckdb.connect(database=":memory:")
    try:
        connection.execute(_CREATE_TABLE_SQL)
        connection.executemany(
            "INSERT INTO parcels VALUES (?, ?, ?, ?)",
            [
                (
                    parcel.parcel_id,
                    parcel.acreage,
                    parcel.lease_expiration_months,
                    parcel.distance_to_substation_miles,
                )
                for parcel in parcel_list
            ],
        )
        rows = connection.execute(
            HARD_FILTER_SQL,
            [
                MIN_ACREAGE,
                MAX_LEASE_EXPIRATION_MONTHS,
                MAX_DISTANCE_TO_SUBSTATION_MILES,
            ],
        ).fetchall()
    finally:
        connection.close()

    kept = {row[0] for row in rows}
    return [parcel for parcel in parcel_list if parcel.parcel_id in kept]
