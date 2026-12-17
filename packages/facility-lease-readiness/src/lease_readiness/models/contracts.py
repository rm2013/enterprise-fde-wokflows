"""Typed contracts for the facility lease readiness workflow.

The workflow decides whether a leased facility can support the EV charging
the tenant requested. It joins agent-extracted lease facts (with citation
grounding) with the certified building specification and deterministic
electrical/clearance rule outputs into one auditable readiness decision.

Engineering standards honored here:

* **Abstention over hallucination** - blank or ungrounded extractions are
  rejected at validation time, and missing upstream metadata surfaces as
  ``MISSING_DATA`` findings plus a structured RFI, never as a guess.
  ``MISSING_DATA`` findings are structurally forbidden from carrying
  expected/observed values.
* **Deterministic core** - all arithmetic and threshold gating lives in
  :mod:`lease_readiness.services.rules_engine` using exact
  :class:`~decimal.Decimal` comparisons.
* **Citation grounding** - every extracted field carries ``source_doc_id``,
  ``page_number`` and a verbatim ``evidence_span``.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

__all__ = [
    "AMPS_PER_EV_CHARGER",
    "CONFIDENCE_THRESHOLD",
    "MISSING_DATA",
    "SAFETY_BUFFER_FT",
    "Citation",
    "Confidence",
    "EvidenceField",
    "ExactDecimal",
    "ExtractedLeaseFacts",
    "ExtractionMetadata",
    "FacilitySpec",
    "Finding",
    "NonBlankStr",
    "PageNumber",
    "ReadinessDecision",
    "ReadinessFlag",
    "ReadinessReport",
    "RequestForInformation",
    "RequirementStatus",
    "RuleBasis",
    "RuleCheck",
    "Severity",
    "SourceSpan",
    "SpecDerivation",
    "SpecField",
    "SpecStatus",
    "is_missing",
    "require_present",
]

MISSING_DATA = "MISSING_DATA"

#: Nameplate draw of one EV charger, in amps.
AMPS_PER_EV_CHARGER = Decimal(40)
#: Working-clearance buffer subtracted from the available clear height, in feet.
SAFETY_BUFFER_FT = Decimal("2.0")
#: Extractions below this confidence are escalated instead of trusted.
CONFIDENCE_THRESHOLD = Decimal("0.85")


def is_missing(value: Any) -> bool:
    """True when ``value`` is absent (``None``) or a blank string.

    Numeric zero and ``Decimal("0")`` are present values, never missing.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def require_present(value: Any, field_name: str) -> Any:
    """Fail closed instead of guessing: raise when ``value`` is missing."""
    if is_missing(value):
        raise ValueError(f"{MISSING_DATA}: {field_name} is required but was not supplied")
    return value


PageNumber = Annotated[int, Field(ge=1)]
NonBlankStr = Annotated[str, Field(min_length=1)]


def _coerce_decimal(value: Any) -> Decimal:
    """Exact decimal for a raw value; booleans and non-finite values rejected.

    Floats go through ``str()`` so ``0.1`` becomes ``Decimal("0.1")`` and a
    binary artifact such as ``0.1 + 0.2`` is preserved rather than silently
    rounded into agreement with ``0.3``.
    """
    if value is None or isinstance(value, bool):
        raise ValueError(f"expected a finite decimal number, got {value!r}")
    if isinstance(value, Decimal):
        candidate = value
    elif isinstance(value, (int, float, str)):
        try:
            candidate = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise ValueError(f"expected a decimal number, got {value!r}") from exc
    else:
        # A Pydantic BeforeValidator must raise ValueError to become a
        # ValidationError; TypeError would escape the validation layer.
        raise ValueError(  # noqa: TRY004
            f"expected a decimal number, got {type(value).__name__}"
        )
    if not candidate.is_finite():
        raise ValueError(f"expected a finite decimal number, got {value!r}")
    return candidate


ExactDecimal = Annotated[Decimal, BeforeValidator(_coerce_decimal)]
Confidence = Annotated[ExactDecimal, Field(ge=0, le=1)]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Citation(_Base):
    """Grounding for one extracted statement.

    ``evidence_span`` must be a verbatim quote from the source page; the
    rules engine uses it to anchor findings and RFIs to the document.
    """

    source_doc_id: NonBlankStr
    page_number: PageNumber
    evidence_span: NonBlankStr


class SourceSpan(_Base):
    """A citation carried into a finding or RFI."""

    source_doc_id: NonBlankStr
    page_number: PageNumber
    evidence_span: NonBlankStr

    @classmethod
    def from_citation(cls, citation: Citation) -> SourceSpan:
        return cls(
            source_doc_id=citation.source_doc_id,
            page_number=citation.page_number,
            evidence_span=citation.evidence_span,
        )


class RuleBasis(_Base):
    """Which rule and which document text a check derives from."""

    rule_id: NonBlankStr
    source_span: SourceSpan | None = None


class EvidenceField(_Base):
    """A single value extracted from the lease, always with its citation.

    The value may be ``None`` (nothing was found in the document), but the
    citation is mandatory either way. A missing value must never be
    inferred - it is reported as ``MISSING_DATA`` downstream.
    """

    value: Any | None = None
    citation: Citation

    @property
    def is_missing(self) -> bool:
        return is_missing(self.value)


class ExtractionMetadata(_Base):
    """Provenance of the agentic extraction pass."""

    model: NonBlankStr
    extracted_at: datetime
    document_token_estimate: Annotated[int, Field(ge=0)]


def _check_evidence(prefix: str, field: EvidenceField) -> None:
    if field.value is not None and is_missing(field.value):
        raise ValueError(
            f"{prefix}: blank value is treated as missing; use None so it is "
            "reported as MISSING_DATA instead of an inferred value"
        )


class ExtractedLeaseFacts(_Base):
    """Structured output of the single-document lease extraction agent."""

    lease_id: NonBlankStr
    requested_ev_chargers: EvidenceField
    lease_stated_panel_amps: EvidenceField
    clear_height_ft: EvidenceField
    required_clear_height_ft: EvidenceField
    extraction_confidence: Confidence
    meta: ExtractionMetadata

    @model_validator(mode="after")
    def _evidence_fields_are_well_formed(self) -> Self:
        for name in (
            "requested_ev_chargers",
            "lease_stated_panel_amps",
            "clear_height_ft",
            "required_clear_height_ft",
        ):
            _check_evidence(name, getattr(self, name))
        return self


class SpecStatus(str, Enum):
    CERTIFIED = "CERTIFIED"
    PROVISIONAL = "PROVISIONAL"
    MISSING = "MISSING"


class SpecDerivation(str, Enum):
    """How a building spec value was obtained."""

    CERTIFIED_RECORD = "CERTIFIED_RECORD"
    ENGINEERED_CALC = "ENGINEERED_CALC"
    FIELD_VERIFIED = "FIELD_VERIFIED"


class SpecField(_Base):
    """One value from the certified facility record with provenance."""

    value: Any | None = None
    source_doc_id: NonBlankStr
    derivation: SpecDerivation = SpecDerivation.CERTIFIED_RECORD


class FacilitySpec(_Base):
    """Certified building specification joined from the facility system.

    All values originate from the facility record; anything absent is
    ``None`` and is reported as ``MISSING_DATA`` rather than defaulted.
    """

    building_id: NonBlankStr
    address: NonBlankStr
    status: SpecStatus = SpecStatus.CERTIFIED
    certified_panel_amps: SpecField
    certified_clear_height_ft: SpecField


class RequirementStatus(str, Enum):
    """Outcome of evaluating one requirement."""

    SATISFIED = "SATISFIED"
    UNSATISFIED = "UNSATISFIED"
    MISSING_DATA = MISSING_DATA
    ESCALATED = "ESCALATED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    BLOCKER = "BLOCKER"


class ReadinessFlag(str, Enum):
    """Explicit machine-readable flags attached to a readiness report."""

    MISSING_ELECTRICAL_SPEC = "MISSING_ELECTRICAL_SPEC"
    EV_POWER_DEFICIT = "EV_POWER_DEFICIT"
    CLEAR_HEIGHT_VIOLATION = "CLEAR_HEIGHT_VIOLATION"
    LOW_CONFIDENCE_EXTRACTION = "LOW_CONFIDENCE_EXTRACTION"


class Finding(_Base):
    """A single rule outcome.

    ``required`` / ``observed`` are ``None`` when the underlying value was
    missing from upstream - the status is then ``MISSING_DATA`` and the
    values are never filled in by guesswork.
    """

    rule_id: NonBlankStr
    subject: str | None = None
    status: RequirementStatus
    severity: Severity
    message: NonBlankStr
    required: Any | None = None
    observed: Any | None = None
    basis: RuleBasis | None = None

    @model_validator(mode="after")
    def _missing_data_never_carries_guessed_values(self) -> Self:
        if self.status is RequirementStatus.MISSING_DATA and (
            self.required is not None or self.observed is not None
        ):
            raise ValueError("MISSING_DATA findings must not carry required/observed values")
        return self


class RequestForInformation(_Base):
    """Structured RFI emitted when upstream metadata is absent."""

    rfi_id: NonBlankStr
    rule_id: NonBlankStr
    subject: str | None = None
    question: NonBlankStr
    missing_fields: list[NonBlankStr] = Field(min_length=1)
    severity: Severity = Severity.BLOCKER
    basis: RuleBasis | None = None


class RuleCheck(_Base):
    """Deterministic rule outputs, their flags, and the decision they imply."""

    findings: list[Finding] = Field(default_factory=list)
    rfis: list[RequestForInformation] = Field(default_factory=list)
    flags: list[ReadinessFlag] = Field(default_factory=list)

    @property
    def blocking_findings(self) -> list[Finding]:
        return [
            finding
            for finding in self.findings
            if finding.severity is Severity.BLOCKER
            and finding.status
            in (
                RequirementStatus.UNSATISFIED,
                RequirementStatus.MISSING_DATA,
                RequirementStatus.ESCALATED,
            )
        ]

    @property
    def is_ready(self) -> bool:
        return not self.blocking_findings

    @property
    def unique_flags(self) -> list[ReadinessFlag]:
        return list(dict.fromkeys(self.flags))


class ReadinessDecision(str, Enum):
    READY = "READY"
    NEEDS_FIELD_RFI = "NEEDS_FIELD_RFI"
    NOT_READY = "NOT_READY"


class ReadinessReport(_Base):
    """Final, auditable readiness outcome for one lease/building pair."""

    lease_id: NonBlankStr
    building_id: NonBlankStr
    decision: ReadinessDecision
    summary: NonBlankStr
    flags: list[ReadinessFlag] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    rfis: list[RequestForInformation] = Field(default_factory=list)
    generated_at: datetime
    rule_set_version: Literal["1.0"] = "1.0"

    @model_validator(mode="after")
    def _decision_is_consistent_with_findings(self) -> Self:
        blocking = [
            finding
            for finding in self.findings
            if finding.severity is Severity.BLOCKER
            and finding.status
            in (
                RequirementStatus.UNSATISFIED,
                RequirementStatus.MISSING_DATA,
                RequirementStatus.ESCALATED,
            )
        ]
        if self.decision is ReadinessDecision.READY and blocking:
            raise ValueError("READY decision is inconsistent with blocking findings")
        if self.decision is ReadinessDecision.NEEDS_FIELD_RFI and not any(
            finding.status
            in (RequirementStatus.MISSING_DATA, RequirementStatus.ESCALATED)
            for finding in self.findings
        ):
            raise ValueError(
                "NEEDS_FIELD_RFI decision requires a MISSING_DATA or ESCALATED finding"
            )
        if self.decision is ReadinessDecision.NOT_READY and not any(
            finding.status is RequirementStatus.UNSATISFIED
            and finding.severity is Severity.BLOCKER
            for finding in self.findings
        ):
            raise ValueError("NOT_READY decision requires at least one UNSATISFIED finding")
        return self
