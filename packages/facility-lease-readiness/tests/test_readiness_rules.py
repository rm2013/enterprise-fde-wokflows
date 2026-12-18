"""Guardrail tests for the EV-charging facility lease readiness workflow.

Five scenarios: a clean quote, NULL amperage abstention, EV power deficit,
clear-height violation, and low-confidence escalation. Boundary values are
asserted inside the relevant scenario.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from lease_readiness.models.contracts import (
    Citation,
    EvidenceField,
    ExtractedLeaseFacts,
    ExtractionMetadata,
    FacilitySpec,
    ReadinessDecision,
    ReadinessFlag,
    RequirementStatus,
    SpecField,
)
from lease_readiness.services.rules_engine import (
    RULE_CLEAR_HEIGHT,
    RULE_EXTRACTION_CONFIDENCE,
    RULE_PANEL_CAPACITY,
    evaluate_extraction_confidence,
)
from lease_readiness.workflow.orchestrator import run_readiness_workflow

GENERATED_AT = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)


def citation(span: str = "Source text.", page: int = 4) -> Citation:
    return Citation(source_doc_id="lease-001", page_number=page, evidence_span=span)


def evidence(value: object, span: str = "Source text.") -> EvidenceField:
    return EvidenceField(value=value, citation=citation(span))


def facts(
    *,
    chargers: object = 4,
    lease_amps: object = None,
    clear_height: object = 10,
    required_height: object = 8,
    confidence: object = "0.95",
) -> ExtractedLeaseFacts:
    return ExtractedLeaseFacts(
        lease_id="lease-001",
        requested_ev_chargers=evidence(chargers),
        lease_stated_panel_amps=evidence(lease_amps),
        clear_height_ft=evidence(clear_height),
        required_clear_height_ft=evidence(required_height),
        extraction_confidence=confidence,
        meta=ExtractionMetadata(
            model="standard-model",
            extracted_at=GENERATED_AT,
            document_token_estimate=45_000,
        ),
    )


def facility(
    *, certified_amps: object = 200, certified_height: object = None
) -> FacilitySpec:
    return FacilitySpec(
        building_id="BLDG-7",
        address="400 Industrial Way",
        certified_panel_amps=SpecField(
            value=certified_amps, source_doc_id="facility-spec-bldg-7"
        ),
        certified_clear_height_ft=SpecField(
            value=certified_height, source_doc_id="facility-spec-bldg-7"
        ),
    )


def audit(
    *, fact_kwargs: dict[str, object] | None = None, spec_kwargs: dict[str, object] | None = None
):
    return run_readiness_workflow(
        facts(**(fact_kwargs or {})),
        facility(**(spec_kwargs or {})),
        generated_at=GENERATED_AT,
    )


def test_clean_quote_is_ready():
    report = audit()
    assert report.decision is ReadinessDecision.READY
    assert report.flags == []
    assert report.rfis == []
    assert all(
        finding.status is RequirementStatus.SATISFIED for finding in report.findings
    )


def test_null_amperage_routes_to_field_rfi():
    report = audit(
        fact_kwargs={"lease_amps": None}, spec_kwargs={"certified_amps": None}
    )
    assert report.decision is ReadinessDecision.NEEDS_FIELD_RFI
    assert ReadinessFlag.MISSING_ELECTRICAL_SPEC in report.flags
    assert report.rfis
    finding = next(
        finding for finding in report.findings if finding.rule_id == RULE_PANEL_CAPACITY
    )
    assert finding.status is RequirementStatus.MISSING_DATA
    # Abstention: a MISSING_DATA finding never carries guessed values.
    assert finding.required is None and finding.observed is None


def test_ev_power_deficit_is_not_ready():
    report = audit(fact_kwargs={"chargers": 5}, spec_kwargs={"certified_amps": 150})
    assert report.decision is ReadinessDecision.NOT_READY
    assert ReadinessFlag.EV_POWER_DEFICIT in report.flags
    finding = next(
        finding for finding in report.findings if finding.rule_id == RULE_PANEL_CAPACITY
    )
    assert finding.status is RequirementStatus.UNSATISFIED
    assert finding.required == Decimal(200)  # 5 chargers x 40 A
    assert finding.observed == Decimal(150)


def test_clear_height_violation_is_not_ready():
    report = audit(fact_kwargs={"clear_height": 9, "required_height": 8})
    assert report.decision is ReadinessDecision.NOT_READY
    assert ReadinessFlag.CLEAR_HEIGHT_VIOLATION in report.flags
    finding = next(
        finding for finding in report.findings if finding.rule_id == RULE_CLEAR_HEIGHT
    )
    assert finding.status is RequirementStatus.UNSATISFIED
    assert finding.required == Decimal(8)
    assert finding.observed == Decimal("7.0")  # 9 ft - 2 ft safety buffer


def test_low_confidence_extraction_escalates():
    report = audit(fact_kwargs={"confidence": "0.84"})
    assert report.decision is ReadinessDecision.NEEDS_FIELD_RFI
    assert ReadinessFlag.LOW_CONFIDENCE_EXTRACTION in report.flags
    finding = next(
        finding
        for finding in report.findings
        if finding.rule_id == RULE_EXTRACTION_CONFIDENCE
    )
    assert finding.status is RequirementStatus.ESCALATED
    assert "facility readiness dossier" in finding.message
    assert "draw" not in finding.message

    # Boundary: exactly 0.85 is trusted, one hundredth below is not.
    boundary = evaluate_extraction_confidence(facts(confidence="0.85"))
    assert boundary.flags == []
    assert boundary.findings[0].status is RequirementStatus.SATISFIED
