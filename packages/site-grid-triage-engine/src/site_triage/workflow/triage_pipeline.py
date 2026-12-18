"""Two-stage site-grid triage pipeline.

Stage 1 is the DuckDB hard filter; Stage 2 is deterministic power/water
sizing and classification. Only parcels that survive Stage 1 ever reach
Stage 2 (or any downstream model call). Rejected parcels are still recorded
in the report as ``REJECT`` with a ``HARD_FILTER_FAILED`` flag so the funnel
output is complete and auditable.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from site_triage.models.triage_schemas import (
    MAX_DISTANCE_TO_SUBSTATION_MILES,
    MAX_LEASE_EXPIRATION_MONTHS,
    MIN_ACREAGE,
    ParcelAssessment,
    ParcelInput,
    SiteClassification,
    TriageFlag,
    TriageReport,
)
from site_triage.services.power_sizing import size_parcels
from site_triage.services.spatial_filter import hard_filter_parcels

__all__ = ["run_triage_pipeline"]


def _stage_one_failures(parcel: ParcelInput) -> list[str]:
    """Name every Stage 1 limit the parcel missed, with its actual value."""
    failures: list[str] = []
    if parcel.acreage < MIN_ACREAGE:
        failures.append(f"acreage {parcel.acreage:f} ac < {MIN_ACREAGE:f} ac")
    if parcel.lease_expiration_months > MAX_LEASE_EXPIRATION_MONTHS:
        failures.append(
            f"lease {parcel.lease_expiration_months} mo > "
            f"{MAX_LEASE_EXPIRATION_MONTHS} mo"
        )
    if parcel.distance_to_substation_miles > MAX_DISTANCE_TO_SUBSTATION_MILES:
        failures.append(
            f"distance {parcel.distance_to_substation_miles:f} mi > "
            f"{MAX_DISTANCE_TO_SUBSTATION_MILES:f} mi"
        )
    return failures


def _stage_one_reject(parcel: ParcelInput) -> ParcelAssessment:
    return ParcelAssessment(
        parcel_id=parcel.parcel_id,
        passed_hard_filters=False,
        classification=SiteClassification.REJECT,
        flags=[TriageFlag.HARD_FILTER_FAILED],
        reason=(
            f"{parcel.parcel_id} failed Stage 1 hard filter: "
            + ", ".join(_stage_one_failures(parcel))
            + "."
        ),
    )


def run_triage_pipeline(
    parcels: Iterable[ParcelInput],
    *,
    generated_at: datetime | None = None,
) -> TriageReport:
    """Run both stages and return assessments in the original parcel order."""
    parcel_list = list(parcels)
    survivors = hard_filter_parcels(parcel_list)
    survivor_ids = {parcel.parcel_id for parcel in survivors}

    # Stage 2 runs on survivors only; rejects never touch the power model.
    assessed = size_parcels(survivors)
    rejected = [
        _stage_one_reject(parcel)
        for parcel in parcel_list
        if parcel.parcel_id not in survivor_ids
    ]

    by_id = {assessment.parcel_id: assessment for assessment in [*assessed, *rejected]}
    ordered = [by_id[parcel.parcel_id] for parcel in parcel_list]
    return TriageReport(
        generated_at=generated_at or datetime.now(UTC),
        total_parcels=len(parcel_list),
        passed_hard_filters=len(survivors),
        assessments=ordered,
    )
