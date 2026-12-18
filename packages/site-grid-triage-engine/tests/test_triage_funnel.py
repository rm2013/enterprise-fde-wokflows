"""Guardrail tests for the two-stage site-grid triage funnel.

Covers DuckDB hard filtering, water moratorium cooling, microgrid bridge
sizing and the infill fulfillment hub fallback, plus pipeline ordering and
abstention when power data is missing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from site_triage.models.triage_schemas import (
    CoolingStrategy,
    ParcelInput,
    SiteClassification,
    TriageFlag,
    WaterStatus,
)
from site_triage.services.power_sizing import assess_parcel, microgrid_bridge_mw
from site_triage.services.spatial_filter import hard_filter_parcels
from site_triage.workflow.triage_pipeline import run_triage_pipeline

GENERATED_AT = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def parcel(
    parcel_id: str = "P-1",
    *,
    acreage: object = "25",
    lease_months: int = 12,
    distance: object = "1.5",
    interconnection: int = 12,
    water: WaterStatus = WaterStatus.ADEQUATE,
    requested: object = "40",
    available: object = "60",
) -> ParcelInput:
    return ParcelInput(
        parcel_id=parcel_id,
        acreage=acreage,
        lease_expiration_months=lease_months,
        distance_to_substation_miles=distance,
        estimated_interconnection_months=interconnection,
        water_status=water,
        requested_it_load_mw=requested,
        available_substation_capacity_mw=available,
    )


# ---------------------------------------------------------------------------
# Stage 1: DuckDB hard filter
# ---------------------------------------------------------------------------


def test_duckdb_hard_filter_applies_all_three_thresholds():
    parcels = [
        parcel("GOOD", acreage="10.0", lease_months=36, distance="3.0"),
        parcel("SMALL", acreage="9.99"),
        parcel("LONG-LEASE", lease_months=37),
        parcel("FAR", distance="3.01"),
    ]
    kept = hard_filter_parcels(parcels)
    assert [candidate.parcel_id for candidate in kept] == ["GOOD"]


def test_duplicate_parcel_ids_are_rejected():
    with pytest.raises(ValueError):
        hard_filter_parcels([parcel(), parcel()])


# ---------------------------------------------------------------------------
# Stage 2: water, microgrid and classification
# ---------------------------------------------------------------------------


def test_water_moratorium_forces_closed_loop_air_cooled():
    moratorium = assess_parcel(parcel(water=WaterStatus.MORATORIUM))
    assert moratorium.cooling_strategy is CoolingStrategy.CLOSED_LOOP_AIR_COOLED
    assert TriageFlag.WATER_MORATORIUM in moratorium.flags
    assert moratorium.classification is SiteClassification.POWERED_SHELL

    constrained = assess_parcel(parcel(water=WaterStatus.CONSTRAINED))
    assert constrained.cooling_strategy is CoolingStrategy.HYBRID

    adequate = assess_parcel(parcel(water=WaterStatus.ADEQUATE))
    assert adequate.cooling_strategy is CoolingStrategy.EVAPORATIVE
    assert adequate.classification is SiteClassification.TURNKEY_DC


def test_microgrid_bridge_is_sized_beyond_24_months():
    long_interconnection = parcel(interconnection=25, requested="40", available="25")
    assert microgrid_bridge_mw(long_interconnection) == Decimal(15)
    assessment = assess_parcel(long_interconnection)
    assert assessment.microgrid_bridge_mw == Decimal(15)
    assert assessment.power_deficit_mw == Decimal(15)
    assert TriageFlag.MICROGRID_BRIDGE_REQUIRED in assessment.flags
    assert TriageFlag.POWER_DEFICIT in assessment.flags
    assert assessment.classification is SiteClassification.POWERED_SHELL

    # Boundary: exactly 24 months needs no bridge.
    assert microgrid_bridge_mw(parcel(interconnection=24)) == Decimal(0)


def test_missing_power_data_is_rejected_not_guessed():
    assessment = assess_parcel(parcel(interconnection=25, available=None))
    assert assessment.classification is SiteClassification.REJECT
    assert TriageFlag.MISSING_POWER_DATA in assessment.flags
    assert assessment.microgrid_bridge_mw is None
    assert assessment.power_deficit_mw is None

    short_interconnection = assess_parcel(parcel(interconnection=12, requested=None))
    assert short_interconnection.classification is SiteClassification.REJECT
    assert TriageFlag.MISSING_POWER_DATA in short_interconnection.flags


def test_infill_hub_fallback_for_small_parcel():
    small = assess_parcel(parcel(acreage="12"))
    assert small.classification is SiteClassification.INFILL_FULFILLMENT_HUB
    assert TriageFlag.INFILL_FALLBACK in small.flags

    power_starved = assess_parcel(
        parcel(acreage="30", interconnection=12, requested="40", available="10")
    )
    assert power_starved.classification is SiteClassification.INFILL_FULFILLMENT_HUB
    assert TriageFlag.POWER_DEFICIT in power_starved.flags
    assert TriageFlag.INFILL_FALLBACK in power_starved.flags


def test_turnkey_dc_when_all_systems_ready():
    assessment = assess_parcel(parcel())
    assert assessment.classification is SiteClassification.TURNKEY_DC
    assert assessment.cooling_strategy is CoolingStrategy.EVAPORATIVE
    assert assessment.microgrid_bridge_mw == Decimal(0)
    assert assessment.power_deficit_mw == Decimal(0)
    assert assessment.flags == []


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


def test_pipeline_orders_assessments_and_records_stage_one_rejects():
    report = run_triage_pipeline(
        [
            parcel("GOOD"),
            parcel("SMALL", acreage="9.99"),
            parcel("FAR", distance="3.01"),
        ],
        generated_at=GENERATED_AT,
    )
    assert report.total_parcels == 3
    assert report.passed_hard_filters == 1
    assert [assessment.parcel_id for assessment in report.assessments] == [
        "GOOD",
        "SMALL",
        "FAR",
    ]
    assert report.generated_at == GENERATED_AT
    rejects = [
        assessment
        for assessment in report.assessments
        if assessment.parcel_id != "GOOD"
    ]
    assert all(
        assessment.classification is SiteClassification.REJECT for assessment in rejects
    )
    assert all(
        TriageFlag.HARD_FILTER_FAILED in assessment.flags for assessment in rejects
    )
    assert all(not assessment.passed_hard_filters for assessment in rejects)
    assert report.counts_by_classification[SiteClassification.REJECT] == 2


def test_stage_one_reject_names_actual_values_and_failed_limits():
    report = run_triage_pipeline(
        [
            parcel("SMALL", acreage="9.99"),
            parcel("LONG-LEASE", lease_months=48),
            parcel("FAR", distance="3.01"),
        ],
        generated_at=GENERATED_AT,
    )
    reasons = {assessment.parcel_id: assessment.reason for assessment in report.assessments}
    assert "SMALL failed Stage 1 hard filter: acreage 9.99 ac < 10.0 ac." == reasons["SMALL"]
    assert "LONG-LEASE failed Stage 1 hard filter: lease 48 mo > 36 mo." == reasons[
        "LONG-LEASE"
    ]
    assert "FAR failed Stage 1 hard filter: distance 3.01 mi > 3.0 mi." == reasons["FAR"]


def test_pipeline_is_deterministic():
    parcels = [parcel("A"), parcel("B", water=WaterStatus.MORATORIUM)]
    first = run_triage_pipeline(parcels, generated_at=GENERATED_AT)
    second = run_triage_pipeline(parcels, generated_at=GENERATED_AT)
    assert first.model_dump() == second.model_dump()
