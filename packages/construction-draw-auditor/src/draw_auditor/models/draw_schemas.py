"""Typed contracts for the construction draw audit workflow.

Covers the structured records extracted from a construction draw package -
the master contract, schedule of values (SOV), AIA G702/G703 pay
application, change orders, lien waivers, the prior-draw record needed for
cross-draw continuity - plus the long-context binder models and the final
auditable reconciliation report.

Engineering standards honored here:

* **Deterministic core** - every monetary value and retainage percentage is
  an exact :class:`decimal.Decimal`; floats are only converted through their
  string form so binary artifacts are preserved rather than hidden.
  ``MONEY_TOLERANCE`` (one cent) is the only permitted comparison slack.
* **Abstention over hallucination** - absent values are ``None`` and surface
  as ``MISSING_DATA`` findings plus a structured RFI, never as defaulted or
  inferred numbers. ``MISSING_DATA`` findings are structurally forbidden
  from carrying expected/observed values.
* **Citation grounding** - every document record carries a
  :class:`Citation` with ``source_doc_id``, ``page_number`` and a verbatim
  ``evidence_span``, and findings propagate the relevant span.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

__all__ = [
    "MISSING_DATA",
    "MONEY_TOLERANCE",
    "BinderIssue",
    "BinderSection",
    "ChangeOrder",
    "ChangeOrderStatus",
    "Citation",
    "DrawBinder",
    "DrawDecision",
    "DrawDocType",
    "DrawDocument",
    "DrawPackage",
    "Finding",
    "LienWaiver",
    "MasterContract",
    "Money",
    "NonBlankStr",
    "NonNegativeMoney",
    "PageNumber",
    "PayAppLine",
    "PayApplication",
    "PriorDrawRecord",
    "Rate",
    "ReconciliationReport",
    "ReconciliationStatus",
    "RequestForInformation",
    "RouteTier",
    "RuleBasis",
    "RuleCheck",
    "ScheduleOfValues",
    "Severity",
    "SourceSpan",
    "SovLine",
    "VendorPayment",
    "WaiverType",
    "is_missing",
    "require_present",
]

MISSING_DATA = "MISSING_DATA"
#: Only permitted slack when comparing dollar amounts or retainage.
MONEY_TOLERANCE = Decimal("0.01")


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
    binary artifact such as ``0.1 + 0.2`` stays ``Decimal("0.30000000000000004")``
    instead of being silently rounded into agreement with ``0.3``.
    """
    if value is None or isinstance(value, bool):
        raise ValueError(f"money must be a finite decimal number, got {value!r}")
    if isinstance(value, Decimal):
        candidate = value
    elif isinstance(value, (int, float, str)):
        try:
            candidate = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise ValueError(f"money must be a decimal number, got {value!r}") from exc
    else:
        # A Pydantic BeforeValidator must raise ValueError to become a
        # ValidationError; TypeError would escape the validation layer.
        raise ValueError(  # noqa: TRY004
            f"money must be a decimal number, got {type(value).__name__}"
        )
    if not candidate.is_finite():
        raise ValueError(f"money must be finite, got {value!r}")
    return candidate


Money = Annotated[Decimal, BeforeValidator(_coerce_decimal)]
NonNegativeMoney = Annotated[Money, Field(ge=0)]
Rate = Annotated[Money, Field(ge=0, le=1)]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Citation(_Base):
    """Grounding for one extracted statement.

    ``evidence_span`` must be a verbatim quote from the source page so every
    downstream finding or RFI can be anchored back to the document.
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


class _Document(_Base):
    """A grounded source document: identifier plus its citation."""

    doc_id: NonBlankStr
    citation: Citation

    @model_validator(mode="after")
    def _document_id_matches_citation(self) -> Self:
        if self.citation.source_doc_id != self.doc_id:
            raise ValueError(
                f"citation source_doc_id {self.citation.source_doc_id!r} does not match "
                f"document id {self.doc_id!r}"
            )
        return self


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class DrawDocType(str, Enum):
    """Document classes that can appear in a construction draw binder."""

    MASTER_CONTRACT = "MASTER_CONTRACT"
    SCHEDULE_OF_VALUES = "SCHEDULE_OF_VALUES"
    PAY_APPLICATION = "PAY_APPLICATION"
    CHANGE_ORDER = "CHANGE_ORDER"
    LIEN_WAIVER = "LIEN_WAIVER"
    VENDOR_LEDGER = "VENDOR_LEDGER"
    OTHER = "OTHER"


class ChangeOrderStatus(str, Enum):
    APPROVED = "APPROVED"
    PENDING = "PENDING"
    REJECTED = "REJECTED"


class WaiverType(str, Enum):
    """AIA-style lien waiver instruments."""

    CONDITIONAL_PROGRESS = "CONDITIONAL_PROGRESS"
    UNCONDITIONAL_PROGRESS = "UNCONDITIONAL_PROGRESS"
    CONDITIONAL_FINAL = "CONDITIONAL_FINAL"
    UNCONDITIONAL_FINAL = "UNCONDITIONAL_FINAL"

    @property
    def is_unconditional(self) -> bool:
        return self in (WaiverType.UNCONDITIONAL_PROGRESS, WaiverType.UNCONDITIONAL_FINAL)


class ReconciliationStatus(str, Enum):
    """Outcome of evaluating one reconciliation check."""

    MATCHED = "MATCHED"
    VARIANCE = "VARIANCE"
    MISSING_DATA = MISSING_DATA
    PENDING = "PENDING"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    BLOCKER = "BLOCKER"


class DrawDecision(str, Enum):
    APPROVED = "APPROVED"
    HOLD_FOR_RFI = "HOLD_FOR_RFI"
    REJECTED = "REJECTED"


RouteTier = Literal["STANDARD", "LONG_CONTEXT"]


# ---------------------------------------------------------------------------
# Contract, schedule of values and pay application
# ---------------------------------------------------------------------------


class MasterContract(_Document):
    """The executed prime contract the draw is measured against."""

    contract_id: NonBlankStr
    project_id: NonBlankStr
    original_contract_sum: NonNegativeMoney
    retainage_rate: Rate | None = None


class SovLine(_Base):
    """One scheduled-value line from the schedule of values."""

    line_number: NonBlankStr
    description: NonBlankStr
    scheduled_value: NonNegativeMoney


class ScheduleOfValues(_Document):
    """The contract's schedule of values (SOV)."""

    contract_id: NonBlankStr
    lines: list[SovLine] = Field(min_length=1)

    @model_validator(mode="after")
    def _line_numbers_are_unique(self) -> Self:
        duplicates = _duplicates(line.line_number for line in self.lines)
        if duplicates:
            raise ValueError(f"duplicate SOV line numbers: {duplicates}")
        return self

    @property
    def total_scheduled_value(self) -> Decimal:
        return sum((line.scheduled_value for line in self.lines), Decimal(0))


class PayAppLine(_Base):
    """One G703 continuation-sheet line on the pay application.

    Every reported value is optional: an absent column is ``None`` (and is
    reported as ``MISSING_DATA``) rather than defaulted. ``previous_billed``
    and ``current_billed`` are exact decimals so the line cap
    ``previous_billed + current_billed <= scheduled_value + approved COs``
    can be evaluated without trusting a reported total.
    """

    line_number: NonBlankStr
    description: NonBlankStr
    scheduled_value: NonNegativeMoney | None = None
    previous_billed: NonNegativeMoney | None = None
    current_billed: NonNegativeMoney | None = None
    reported_retainage: NonNegativeMoney | None = None

    def total_billed(self) -> Decimal | None:
        """Cumulative billed amount, or ``None`` if a component is missing."""
        if self.previous_billed is None or self.current_billed is None:
            return None
        return self.previous_billed + self.current_billed


class PayApplication(_Document):
    """AIA G702 application and certificate for payment, with its G703 lines."""

    contract_id: NonBlankStr
    application_number: Annotated[int, Field(ge=1)]
    period_end: date
    contract_sum: Money | None = None  # line 1
    net_change_orders: Money | None = None  # line 2
    contract_sum_to_date: Money | None = None  # line 3
    total_completed_and_stored: NonNegativeMoney | None = None  # line 4
    retainage: NonNegativeMoney | None = None  # line 5
    total_earned_less_retainage: Money | None = None  # line 6
    previous_certificates: NonNegativeMoney | None = None  # line 7
    current_payment_due: Money | None = None  # line 8
    balance_to_finish: Money | None = None  # line 9
    lines: list[PayAppLine] = Field(default_factory=list)

    @model_validator(mode="after")
    def _line_numbers_are_unique(self) -> Self:
        duplicates = _duplicates(line.line_number for line in self.lines)
        if duplicates:
            raise ValueError(f"duplicate G703 line numbers: {duplicates}")
        return self


class ChangeOrder(_Document):
    """An executed or proposed change order against the prime contract."""

    change_order_number: NonBlankStr
    description: NonBlankStr
    amount: Money
    status: ChangeOrderStatus
    approved_on: date | None = None
    sov_line_number: str | None = None


class LienWaiver(_Document):
    """A lien waiver releasing claims for payment, per vendor and date."""

    vendor_id: NonBlankStr
    waiver_type: WaiverType
    through_date: date
    amount: NonNegativeMoney
    notarized: bool = False


class VendorPayment(_Document):
    """A payment made to a vendor in a draw."""

    vendor_id: NonBlankStr
    amount: NonNegativeMoney
    paid_on: date


class PriorDrawRecord(_Base):
    """Draw N-1 as certified: its period end and the vendors it paid.

    Draw N must hold a notarized unconditional waiver for every vendor paid
    here before it can be approved.
    """

    draw_number: Annotated[int, Field(ge=1)]
    period_end: date
    vendor_payments: list[VendorPayment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _payment_ids_are_unique(self) -> Self:
        duplicates = _duplicates(payment.doc_id for payment in self.vendor_payments)
        if duplicates:
            raise ValueError(f"duplicate prior-draw payment ids: {duplicates}")
        return self


class DrawPackage(_Base):
    """One draw submission: contract, SOV, pay app, supporting docs and Draw N-1."""

    project_id: NonBlankStr
    draw_number: Annotated[int, Field(ge=1)]
    contract: MasterContract
    schedule_of_values: ScheduleOfValues
    pay_application: PayApplication
    change_orders: list[ChangeOrder] = Field(default_factory=list)
    lien_waivers: list[LienWaiver] = Field(default_factory=list)
    prior_draw: PriorDrawRecord | None = None

    @model_validator(mode="after")
    def _cross_document_consistency(self) -> Self:
        if self.contract.project_id != self.project_id:
            raise ValueError(
                f"contract project_id {self.contract.project_id!r} does not match "
                f"package project_id {self.project_id!r}"
            )
        contract_ids = {
            self.contract.contract_id,
            self.schedule_of_values.contract_id,
            self.pay_application.contract_id,
        }
        if len(contract_ids) != 1:
            raise ValueError(f"documents reference different contract ids: {sorted(contract_ids)}")
        if self.prior_draw is not None and self.prior_draw.draw_number >= self.draw_number:
            raise ValueError(
                f"prior draw number {self.prior_draw.draw_number} must be before "
                f"draw {self.draw_number}"
            )
        doc_ids = [
            self.contract.doc_id,
            self.schedule_of_values.doc_id,
            self.pay_application.doc_id,
            *(order.doc_id for order in self.change_orders),
            *(waiver.doc_id for waiver in self.lien_waivers),
        ]
        duplicates = _duplicates(doc_ids)
        if duplicates:
            raise ValueError(f"duplicate document ids in draw package: {duplicates}")
        return self


def _duplicates(values: Any) -> list[str]:
    return sorted(value for value, count in Counter(values).items() if count > 1)


# ---------------------------------------------------------------------------
# Long-context binder
# ---------------------------------------------------------------------------


class DrawDocument(_Base):
    """One raw document to be placed in the audit binder.

    ``text`` is the extracted text; ``token_estimate`` may be supplied by the
    ingest pipeline and always wins over the deterministic heuristic.
    """

    doc_id: NonBlankStr
    doc_type: DrawDocType
    title: NonBlankStr
    page_count: PageNumber
    text: str | None = None
    token_estimate: Annotated[int, Field(ge=0)] | None = None


class BinderIssue(_Base):
    """A deterministic ingest problem found while assembling a binder."""

    code: NonBlankStr
    severity: Severity
    message: NonBlankStr
    doc_id: str | None = None
    doc_type: DrawDocType | None = None

    @property
    def is_blocking(self) -> bool:
        return self.severity is Severity.BLOCKER


class BinderSection(_Base):
    """All documents of one type, in binder order."""

    doc_type: DrawDocType
    doc_ids: list[NonBlankStr] = Field(default_factory=list)
    token_estimate: Annotated[int, Field(ge=0)] = 0


class DrawBinder(_Base):
    """Ordered, deduplicated document set ready for the long-context audit."""

    project_id: NonBlankStr
    draw_number: Annotated[int, Field(ge=1)]
    documents: list[DrawDocument] = Field(default_factory=list)
    sections: list[BinderSection] = Field(default_factory=list)
    total_token_estimate: Annotated[int, Field(ge=0)] = 0
    route_tier: RouteTier = "STANDARD"
    issues: list[BinderIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sections_describe_documents(self) -> Self:
        known = {document.doc_id for document in self.documents}
        for section in self.sections:
            unknown = sorted(set(section.doc_ids) - known)
            if unknown:
                raise ValueError(f"binder section references unknown documents: {unknown}")
        section_total = sum(section.token_estimate for section in self.sections)
        if section_total != self.total_token_estimate:
            raise ValueError(
                f"section token estimates sum to {section_total}, "
                f"not total_token_estimate {self.total_token_estimate}"
            )
        return self

    @property
    def missing_doc_types(self) -> list[DrawDocType]:
        return [
            issue.doc_type
            for issue in self.issues
            if issue.code == "MISSING_DOCUMENT" and issue.doc_type is not None
        ]

    @property
    def is_complete(self) -> bool:
        return not any(issue.is_blocking for issue in self.issues)


# ---------------------------------------------------------------------------
# Findings, RFIs and the reconciliation report
# ---------------------------------------------------------------------------


class Finding(_Base):
    """A single reconciliation outcome.

    ``expected`` / ``observed`` are ``None`` when the underlying value was
    missing upstream - the status is then ``MISSING_DATA`` and the values are
    never filled in by guesswork.
    """

    rule_id: NonBlankStr
    subject: str | None = None
    status: ReconciliationStatus
    severity: Severity
    message: NonBlankStr
    expected: Any | None = None
    observed: Any | None = None
    basis: RuleBasis | None = None

    @model_validator(mode="after")
    def _missing_data_never_carries_guessed_values(self) -> Self:
        if self.status is ReconciliationStatus.MISSING_DATA and (
            self.expected is not None or self.observed is not None
        ):
            raise ValueError("MISSING_DATA findings must not carry expected/observed values")
        return self


class RequestForInformation(_Base):
    """Structured RFI emitted when a draw document or value is absent."""

    rfi_id: NonBlankStr
    rule_id: NonBlankStr
    subject: str | None = None
    question: NonBlankStr
    missing_fields: list[NonBlankStr] = Field(min_length=1)
    severity: Severity = Severity.BLOCKER
    basis: RuleBasis | None = None


class RuleCheck(_Base):
    """Deterministic outputs of one or more reconciliation rules."""

    findings: list[Finding] = Field(default_factory=list)
    rfis: list[RequestForInformation] = Field(default_factory=list)

    @property
    def blocking_findings(self) -> list[Finding]:
        return [
            finding
            for finding in self.findings
            if finding.severity is Severity.BLOCKER
            and finding.status
            in (ReconciliationStatus.VARIANCE, ReconciliationStatus.MISSING_DATA)
        ]

    @property
    def is_clean(self) -> bool:
        return not self.blocking_findings


class ReconciliationReport(_Base):
    """Final, auditable reconciliation outcome for one draw package."""

    project_id: NonBlankStr
    draw_number: Annotated[int, Field(ge=1)]
    application_number: Annotated[int, Field(ge=1)]
    decision: DrawDecision
    summary: NonBlankStr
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
            in (ReconciliationStatus.VARIANCE, ReconciliationStatus.MISSING_DATA)
        ]
        if self.decision is DrawDecision.APPROVED and blocking:
            raise ValueError("APPROVED decision is inconsistent with blocking findings")
        if self.decision is DrawDecision.HOLD_FOR_RFI and not any(
            finding.status is ReconciliationStatus.MISSING_DATA for finding in self.findings
        ):
            raise ValueError("HOLD_FOR_RFI decision requires at least one MISSING_DATA finding")
        if self.decision is DrawDecision.REJECTED and not any(
            finding.status is ReconciliationStatus.VARIANCE
            and finding.severity is Severity.BLOCKER
            for finding in self.findings
        ):
            raise ValueError("REJECTED decision requires at least one blocking VARIANCE finding")
        return self
