"""Stage 2: deterministic power/water sizing and parcel classification.

Runs only on parcels that survived the DuckDB hard filter. All math is
exact :class:`decimal.Decimal`; nothing here calls an LLM.

* ``microgrid_bridge_mw`` is the shortfall between requested IT load and
  available substation capacity, and only exists when the estimated
  interconnection horizon exceeds 24 months.
* A ``MORATORIUM`` water status forces ``CLOSED_LOOP_AIR_COOLED`` cooling.
* Classification ladder: ``TURNKEY_DC`` when power, water and
  interconnection are ready; ``POWERED_SHELL`` when power exists but needs
  a microgrid bridge or water mitigation; ``INFILL_FULFILLMENT_HUB`` when
  the parcel is too small for a DC or the load cannot be bridged; and
  ``REJECT`` when critical power data is missing.
"""

from __future__ import annotations

from decimal import Decimal

from site_triage.models.triage_schemas import (
    MICROGRID_TRIGGER_MONTHS,
    MIN_DC_ACREAGE,
    CoolingStrategy,
    ParcelAssessment,
    ParcelInput,
    SiteClassification,
    TriageFlag,
    WaterStatus,
)

__all__ = [
    "assess_parcel",
    "classify_site",
    "cooling_strategy_for",
    "microgrid_bridge_mw",
    "power_deficit_mw",
    "size_parcels",
]


def cooling_strategy_for(water_status: WaterStatus) -> CoolingStrategy:
    """Deterministic cooling strategy for a water status.

    A moratorium always forces closed-loop air cooling; a constrained supply
    uses hybrid cooling; otherwise evaporative cooling is available.
    """
    if water_status is WaterStatus.MORATORIUM:
        return CoolingStrategy.CLOSED_LOOP_AIR_COOLED
    if water_status is WaterStatus.CONSTRAINED:
        return CoolingStrategy.HYBRID
    return CoolingStrategy.EVAPORATIVE


def microgrid_bridge_mw(parcel: ParcelInput) -> Decimal | None:
    """Microgrid MW needed until utility interconnection lands.

    Zero when interconnection is within 24 months. Beyond that horizon it
    is ``max(0, requested_it_load_mw - available_substation_capacity_mw)``,
    or ``None`` when either figure is missing (never guessed).
    """
    if parcel.estimated_interconnection_months <= MICROGRID_TRIGGER_MONTHS:
        return Decimal(0)
    if (
        parcel.requested_it_load_mw is None
        or parcel.available_substation_capacity_mw is None
    ):
        return None
    return max(
        Decimal(0),
        parcel.requested_it_load_mw - parcel.available_substation_capacity_mw,
    )


def power_deficit_mw(parcel: ParcelInput) -> Decimal | None:
    """Requested load minus available substation capacity, floored at zero."""
    if (
        parcel.requested_it_load_mw is None
        or parcel.available_substation_capacity_mw is None
    ):
        return None
    return max(
        Decimal(0),
        parcel.requested_it_load_mw - parcel.available_substation_capacity_mw,
    )


def classify_site(
    parcel: ParcelInput,
    *,
    bridge_mw: Decimal | None,
    deficit_mw: Decimal | None,
) -> SiteClassification:
    """Classify a parcel that already passed the Stage 1 hard filters."""
    if (
        parcel.requested_it_load_mw is None
        or parcel.available_substation_capacity_mw is None
        or deficit_mw is None
    ):
        return SiteClassification.REJECT
    if parcel.acreage < MIN_DC_ACREAGE:
        return SiteClassification.INFILL_FULFILLMENT_HUB
    if deficit_mw == 0:
        if (
            parcel.water_status is WaterStatus.MORATORIUM
            or parcel.estimated_interconnection_months > MICROGRID_TRIGGER_MONTHS
        ):
            return SiteClassification.POWERED_SHELL
        return SiteClassification.TURNKEY_DC
    if (
        parcel.estimated_interconnection_months > MICROGRID_TRIGGER_MONTHS
        and bridge_mw is not None
    ):
        return SiteClassification.POWERED_SHELL
    return SiteClassification.INFILL_FULFILLMENT_HUB


def _reason(
    parcel: ParcelInput,
    classification: SiteClassification,
    *,
    bridge_mw: Decimal | None,
) -> str:
    if classification is SiteClassification.TURNKEY_DC:
        return "Turnkey data center: power, water and interconnection are ready."
    if classification is SiteClassification.POWERED_SHELL:
        reasons: list[str] = []
        if parcel.water_status is WaterStatus.MORATORIUM:
            reasons.append("water moratorium requires closed-loop air cooling")
        if parcel.estimated_interconnection_months > MICROGRID_TRIGGER_MONTHS:
            bridge = "unknown" if bridge_mw is None else f"{bridge_mw.normalize():f}"
            reasons.append(
                f"interconnection takes {parcel.estimated_interconnection_months} "
                f"months so a {bridge} MW microgrid bridge is required"
            )
        return "Powered shell: " + "; ".join(reasons) + "."
    if classification is SiteClassification.INFILL_FULFILLMENT_HUB:
        if parcel.acreage < MIN_DC_ACREAGE:
            return (
                f"Infill fallback: {parcel.acreage.normalize():f} acres is below the "
                f"{MIN_DC_ACREAGE.normalize():f}-acre data-center minimum."
            )
        return (
            "Infill fallback: requested DC load exceeds available power and no "
            "microgrid bridge applies."
        )
    return (
        "Reject: requested IT load or available substation capacity is missing; "
        "the funnel does not guess power figures."
    )


def assess_parcel(parcel: ParcelInput) -> ParcelAssessment:
    """Run Stage 2 for one parcel that passed Stage 1."""
    bridge = microgrid_bridge_mw(parcel)
    deficit = power_deficit_mw(parcel)
    classification = classify_site(parcel, bridge_mw=bridge, deficit_mw=deficit)

    flags: list[TriageFlag] = []
    if parcel.water_status is WaterStatus.MORATORIUM:
        flags.append(TriageFlag.WATER_MORATORIUM)
    if (
        bridge is None
        or parcel.requested_it_load_mw is None
        or parcel.available_substation_capacity_mw is None
    ):
        flags.append(TriageFlag.MISSING_POWER_DATA)
    elif bridge > 0:
        flags.append(TriageFlag.MICROGRID_BRIDGE_REQUIRED)
    if deficit is not None and deficit > 0:
        flags.append(TriageFlag.POWER_DEFICIT)
    if classification is SiteClassification.INFILL_FULFILLMENT_HUB:
        flags.append(TriageFlag.INFILL_FALLBACK)

    return ParcelAssessment(
        parcel_id=parcel.parcel_id,
        passed_hard_filters=True,
        classification=classification,
        cooling_strategy=cooling_strategy_for(parcel.water_status),
        microgrid_bridge_mw=bridge,
        power_deficit_mw=deficit,
        flags=flags,
        reason=_reason(parcel, classification, bridge_mw=bridge),
    )


def size_parcels(parcels: list[ParcelInput]) -> list[ParcelAssessment]:
    """Assess every parcel in input order."""
    return [assess_parcel(parcel) for parcel in parcels]
