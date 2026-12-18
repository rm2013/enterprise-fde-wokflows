"""Deterministic EV-charging readiness rules for facility lease readiness.

Pure logic only: no network, no LLM, no ambient state. Every numeric
comparison is done on exact :class:`decimal.Decimal` values, and anything
that cannot be interpreted deterministically is reported as
``MISSING_DATA`` together with a structured RFI instead of being guessed.

Rules
-----
* **EV-AMPACITY** - the EV load is ``requested_ev_chargers * 40`` amps.
* **PANEL-CAPACITY** - the EV load must fit the certified panel rating,
  falling back to the lease-stated rating; if both are absent the draw is
  flagged ``MISSING_ELECTRICAL_SPEC`` and routed to a field RFI.
* **CLEAR-HEIGHT** - available clear height minus a 2.0 ft safety buffer
  must still meet the required working clearance.
* **EXTRACTION-CONFIDENCE** - extractions below 0.85 are escalated to
  human verification instead of being trusted.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from lease_readiness.models.contracts import (
    AMPS_PER_EV_CHARGER,
    CONFIDENCE_THRESHOLD,
    MISSING_DATA,
    SAFETY_BUFFER_FT,
    EvidenceField,
    ExtractedLeaseFacts,
    FacilitySpec,
    Finding,
    ReadinessDecision,
    ReadinessFlag,
    RequestForInformation,
    RequirementStatus,
    RuleBasis,
    RuleCheck,
    Severity,
    SourceSpan,
    SpecField,
    SpecStatus,
    is_missing,
)

__all__ = [
    "RULE_CLEAR_HEIGHT",
    "RULE_EV_AMPACITY",
    "RULE_EXTRACTION_CONFIDENCE",
    "RULE_PANEL_CAPACITY",
    "compute_ev_amps",
    "decide_readiness",
    "evaluate_clear_height",
    "evaluate_ev_power",
    "evaluate_extraction_confidence",
    "resolve_clear_height_ft",
    "resolve_panel_amps",
]

RULE_EV_AMPACITY = "EV-AMPACITY"
RULE_PANEL_CAPACITY = "PANEL-CAPACITY"
RULE_CLEAR_HEIGHT = "CLEAR-HEIGHT"
RULE_EXTRACTION_CONFIDENCE = "EXTRACTION-CONFIDENCE"

_BLOCKING_STATUSES = (
    RequirementStatus.UNSATISFIED,
    RequirementStatus.MISSING_DATA,
    RequirementStatus.ESCALATED,
)


# ---------------------------------------------------------------------------
# Exact numeric handling
# ---------------------------------------------------------------------------


def _try_decimal(value: Any) -> Decimal | None:
    """Exact decimal for a numeric value, or ``None`` when not interpretable.

    Floats are converted through their string form so binary artifacts never
    leak into comparisons. Booleans, non-finite values and free text such as
    ``"200A"`` are rejected rather than guessed at.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        candidate = value
    elif isinstance(value, (int, float, str)):
        try:
            candidate = Decimal(str(value).strip())
        except InvalidOperation:
            return None
    else:
        return None
    return candidate if candidate.is_finite() else None


def _fmt(value: Any) -> str:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)


def compute_ev_amps(charger_count: Any) -> Decimal | None:
    """EV service load in amps: ``requested_ev_chargers * 40``.

    Returns ``None`` when the charger count is absent, negative, or not a
    whole number - it is never rounded or coerced into a usable count.
    """
    count = _try_decimal(charger_count)
    if count is None or count < 0 or count != count.to_integral_value():
        return None
    return count * AMPS_PER_EV_CHARGER


def resolve_panel_amps(lease_stated_amps: Any, certified_amps: Any) -> Decimal | None:
    """Available panel amps: certified record wins, then lease text, else None.

    Values are never averaged or combined; an absent certified rating does
    not make the lease-stated rating certified.
    """
    certified = _try_decimal(certified_amps)
    if certified is not None:
        return certified
    return _try_decimal(lease_stated_amps)


def resolve_clear_height_ft(
    lease_height_ft: Any,
    certified_height_ft: Any,
    *,
    spec_status: SpecStatus = SpecStatus.CERTIFIED,
) -> Decimal | None:
    """Available clear height: certified record first, then lease extraction."""
    if spec_status is not SpecStatus.MISSING:
        certified = _try_decimal(certified_height_ft)
        if certified is not None:
            return certified
    return _try_decimal(lease_height_ft)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _spec_value(spec: FacilitySpec, field: SpecField | None) -> Any | None:
    """Usable spec value, or ``None`` when uncertified/absent."""
    if spec.status is SpecStatus.MISSING or field is None:
        return None
    return None if is_missing(field.value) else field.value


def _basis(rule_id: str, field: EvidenceField | None = None) -> RuleBasis:
    span = SourceSpan.from_citation(field.citation) if field is not None else None
    return RuleBasis(rule_id=rule_id, source_span=span)


def _merge(*checks: RuleCheck) -> RuleCheck:
    return RuleCheck(
        findings=[finding for check in checks for finding in check.findings],
        rfis=[rfi for check in checks for rfi in check.rfis],
        flags=[flag for check in checks for flag in check.flags],
    )


def _missing_check(
    *,
    rule_id: str,
    index: int,
    missing_fields: list[str],
    question: str,
    basis: RuleBasis,
    subject: str | None = None,
    severity: Severity = Severity.BLOCKER,
) -> RuleCheck:
    finding = Finding(
        rule_id=rule_id,
        subject=subject,
        status=RequirementStatus.MISSING_DATA,
        severity=severity,
        message=(
            f"{MISSING_DATA}: cannot evaluate {rule_id}: "
            f"{', '.join(missing_fields)} missing or not deterministically interpretable"
        ),
        basis=basis,
    )
    rfi = RequestForInformation(
        rfi_id=f"RFI-{rule_id}-{index:02d}",
        rule_id=rule_id,
        subject=subject,
        question=question,
        missing_fields=missing_fields,
        severity=severity,
        basis=basis,
    )
    return RuleCheck(findings=[finding], rfis=[rfi])


# ---------------------------------------------------------------------------
# EV electrical rules
# ---------------------------------------------------------------------------


def evaluate_ev_power(
    requirement: ExtractedLeaseFacts,
    spec: FacilitySpec,
    *,
    index: int = 0,
) -> RuleCheck:
    """Compute the EV load and check it against the available panel amps."""
    checks: list[RuleCheck] = []

    charger_count = requirement.requested_ev_chargers.value
    ev_amps = compute_ev_amps(charger_count)
    if ev_amps is None:
        return _missing_check(
            rule_id=RULE_EV_AMPACITY,
            index=index,
            missing_fields=["requested_ev_chargers"],
            question=(
                "How many EV chargers does the lease request, and what is each "
                "charger's nameplate draw?"
            ),
            basis=_basis(RULE_EV_AMPACITY, requirement.requested_ev_chargers),
        )
    checks.append(
        RuleCheck(
            findings=[
                Finding(
                    rule_id=RULE_EV_AMPACITY,
                    status=RequirementStatus.SATISFIED,
                    severity=Severity.INFO,
                    message=(
                        f"EV load computed: {_fmt(charger_count)} charger(s) x "
                        f"{_fmt(AMPS_PER_EV_CHARGER)} A = {_fmt(ev_amps)} A"
                    ),
                    observed=ev_amps,
                    basis=_basis(RULE_EV_AMPACITY, requirement.requested_ev_chargers),
                )
            ]
        )
    )

    panel_amps = resolve_panel_amps(
        requirement.lease_stated_panel_amps.value,
        _spec_value(spec, spec.certified_panel_amps),
    )
    panel_basis = _basis(RULE_PANEL_CAPACITY, requirement.lease_stated_panel_amps)
    if panel_amps is None:
        check = _missing_check(
            rule_id=RULE_PANEL_CAPACITY,
            index=index,
            missing_fields=["certified_panel_amps", "lease_stated_panel_amps"],
            question=(
                f"What is the certified electrical panel rating for building "
                f"{spec.building_id}, and what panel rating does the lease state?"
            ),
            basis=panel_basis,
        )
        check.flags.append(ReadinessFlag.MISSING_ELECTRICAL_SPEC)
        checks.append(check)
    elif ev_amps > panel_amps:
        checks.append(
            RuleCheck(
                findings=[
                    Finding(
                        rule_id=RULE_PANEL_CAPACITY,
                        status=RequirementStatus.UNSATISFIED,
                        severity=Severity.BLOCKER,
                        message=(
                            f"EV load {_fmt(ev_amps)} A exceeds available panel "
                            f"capacity {_fmt(panel_amps)} A"
                        ),
                        required=ev_amps,
                        observed=panel_amps,
                        basis=panel_basis,
                    )
                ],
                flags=[ReadinessFlag.EV_POWER_DEFICIT],
            )
        )
    else:
        checks.append(
            RuleCheck(
                findings=[
                    Finding(
                        rule_id=RULE_PANEL_CAPACITY,
                        status=RequirementStatus.SATISFIED,
                        severity=Severity.INFO,
                        message=(
                            f"EV load {_fmt(ev_amps)} A fits available panel "
                            f"capacity {_fmt(panel_amps)} A"
                        ),
                        required=ev_amps,
                        observed=panel_amps,
                        basis=panel_basis,
                    )
                ]
            )
        )
    return _merge(*checks)


def evaluate_clear_height(
    requirement: ExtractedLeaseFacts,
    spec: FacilitySpec,
    *,
    index: int = 0,
) -> RuleCheck:
    """Check clear height minus the 2.0 ft safety buffer against the requirement."""
    clear_height = resolve_clear_height_ft(
        requirement.clear_height_ft.value,
        _spec_value(spec, spec.certified_clear_height_ft),
        spec_status=spec.status,
    )
    required = _try_decimal(requirement.required_clear_height_ft.value)
    basis = _basis(RULE_CLEAR_HEIGHT, requirement.clear_height_ft)

    if clear_height is None or required is None:
        missing: list[str] = []
        if clear_height is None:
            missing.extend(["certified_clear_height_ft", "clear_height_ft"])
        if required is None:
            missing.append("required_clear_height_ft")
        return _missing_check(
            rule_id=RULE_CLEAR_HEIGHT,
            index=index,
            missing_fields=missing,
            question=(
                f"What is the certified clear height for building {spec.building_id}, "
                "and what working clearance does the lease require?"
            ),
            basis=basis,
        )

    usable = clear_height - SAFETY_BUFFER_FT
    if usable < required:
        return RuleCheck(
            findings=[
                Finding(
                    rule_id=RULE_CLEAR_HEIGHT,
                    status=RequirementStatus.UNSATISFIED,
                    severity=Severity.BLOCKER,
                    message=(
                        f"Usable clear height {_fmt(usable)} ft "
                        f"({_fmt(clear_height)} ft - {_fmt(SAFETY_BUFFER_FT)} ft safety "
                        f"buffer) is below the required {_fmt(required)} ft"
                    ),
                    required=required,
                    observed=usable,
                    basis=basis,
                )
            ],
            flags=[ReadinessFlag.CLEAR_HEIGHT_VIOLATION],
        )
    return RuleCheck(
        findings=[
            Finding(
                rule_id=RULE_CLEAR_HEIGHT,
                status=RequirementStatus.SATISFIED,
                severity=Severity.INFO,
                message=(
                    f"Usable clear height {_fmt(usable)} ft "
                    f"({_fmt(clear_height)} ft - {_fmt(SAFETY_BUFFER_FT)} ft safety "
                    f"buffer) meets the required {_fmt(required)} ft"
                ),
                required=required,
                observed=usable,
                basis=basis,
            )
        ]
    )


def evaluate_extraction_confidence(
    requirement: ExtractedLeaseFacts,
    *,
    index: int = 0,
) -> RuleCheck:
    """Escalate extractions below the 0.85 confidence threshold."""
    rule_id = RULE_EXTRACTION_CONFIDENCE
    confidence = requirement.extraction_confidence
    basis = RuleBasis(rule_id=rule_id)

    if confidence < CONFIDENCE_THRESHOLD:
        finding = Finding(
            rule_id=rule_id,
            status=RequirementStatus.ESCALATED,
            severity=Severity.BLOCKER,
            message=(
                f"Extraction confidence {_fmt(confidence)} is below the "
                f"{_fmt(CONFIDENCE_THRESHOLD)} threshold; human verification is required "
                "before this facility readiness dossier is trusted."
            ),
            observed=confidence,
            basis=basis,
        )
        rfi = RequestForInformation(
            rfi_id=f"RFI-{rule_id}-{index:02d}",
            rule_id=rule_id,
            question=(
                "Re-extract the lease terms and verify the EV charger count, panel "
                "rating and clear height against the source pages."
            ),
            missing_fields=["verified_extraction"],
            severity=Severity.BLOCKER,
            basis=basis,
        )
        return RuleCheck(
            findings=[finding],
            rfis=[rfi],
            flags=[ReadinessFlag.LOW_CONFIDENCE_EXTRACTION],
        )

    return RuleCheck(
        findings=[
            Finding(
                rule_id=rule_id,
                status=RequirementStatus.SATISFIED,
                severity=Severity.INFO,
                message=(
                    f"Extraction confidence {_fmt(confidence)} meets the "
                    f"{_fmt(CONFIDENCE_THRESHOLD)} threshold."
                ),
                observed=confidence,
                basis=basis,
            )
        ]
    )


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


def decide_readiness(findings: list[Finding]) -> ReadinessDecision:
    """Map rule findings to a decision.

    A low-confidence extraction escalates before anything else: untrusted
    numbers are never used to approve or reject a draw. Beyond that a known
    failure dominates missing data, because an unsatisfied blocker cannot be
    resolved by supplying more documents.
    """
    blocking = [
        finding
        for finding in findings
        if finding.severity is Severity.BLOCKER and finding.status in _BLOCKING_STATUSES
    ]
    if any(finding.status is RequirementStatus.ESCALATED for finding in blocking):
        return ReadinessDecision.NEEDS_FIELD_RFI
    if any(finding.status is RequirementStatus.UNSATISFIED for finding in blocking):
        return ReadinessDecision.NOT_READY
    if blocking:
        return ReadinessDecision.NEEDS_FIELD_RFI
    return ReadinessDecision.READY
