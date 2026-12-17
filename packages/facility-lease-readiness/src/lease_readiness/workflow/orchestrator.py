"""Workflow orchestration for the facility lease readiness audit.

The orchestrator is the deterministic seam of the hybrid workflow: it runs
every rule check over the extracted lease facts and the certified facility
spec, merges findings, RFIs and flags, and assembles the final auditable
:class:`~lease_readiness.models.contracts.ReadinessReport`.

No LLM is called here. Extraction happens upstream (agentic edge) and its
output must already be citation-grounded; everything after that is pure
Python with exact Decimal arithmetic.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from lease_readiness.models.contracts import (
    ExtractedLeaseFacts,
    FacilitySpec,
    Finding,
    ReadinessFlag,
    ReadinessReport,
    RequirementStatus,
    RuleCheck,
)
from lease_readiness.services.rules_engine import (
    decide_readiness,
    evaluate_clear_height,
    evaluate_ev_power,
    evaluate_extraction_confidence,
)

__all__ = ["LeaseReadinessOrchestrator", "run_readiness_workflow"]


def _merge(*checks: RuleCheck) -> RuleCheck:
    return RuleCheck(
        findings=[finding for check in checks for finding in check.findings],
        rfis=[rfi for check in checks for rfi in check.rfis],
        flags=[flag for check in checks for flag in check.flags],
    )


def _summary(findings: list[Finding]) -> str:
    counts = Counter(finding.status for finding in findings)
    return (
        f"{len(findings)} check(s): "
        f"{counts[RequirementStatus.SATISFIED]} satisfied, "
        f"{counts[RequirementStatus.UNSATISFIED]} unsatisfied, "
        f"{counts[RequirementStatus.MISSING_DATA]} missing data, "
        f"{counts[RequirementStatus.ESCALATED]} escalated, "
        f"{counts[RequirementStatus.NOT_APPLICABLE]} not applicable"
    )


def run_readiness_workflow(
    facts: ExtractedLeaseFacts,
    spec: FacilitySpec,
    *,
    generated_at: datetime | None = None,
) -> ReadinessReport:
    """Run every deterministic rule and assemble the auditable report.

    Flags are deduplicated in first-seen order so the report is stable
    regardless of how many lines raised the same condition.
    """
    merged = _merge(
        evaluate_ev_power(facts, spec),
        evaluate_clear_height(facts, spec),
        evaluate_extraction_confidence(facts),
    )
    decision = decide_readiness(merged.findings)
    flags: list[ReadinessFlag] = merged.unique_flags
    return ReadinessReport(
        lease_id=facts.lease_id,
        building_id=spec.building_id,
        decision=decision,
        summary=_summary(merged.findings),
        flags=flags,
        findings=merged.findings,
        rfis=merged.rfis,
        generated_at=generated_at or datetime.now(UTC),
    )


class LeaseReadinessOrchestrator:
    """Thin workflow object with an injectable clock for deterministic runs."""

    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))

    def audit(
        self, facts: ExtractedLeaseFacts, spec: FacilitySpec
    ) -> ReadinessReport:
        return run_readiness_workflow(facts, spec, generated_at=self._clock())
