"""Typed contracts for the site-grid triage funnel.

The funnel screens candidate parcels in two stages:

* **Stage 1 (deterministic, DuckDB)** - hard-filter on acreage, remaining
  lease term and distance to the substation before any model is invoked.
* **Stage 2 (deterministic, Python)** - size the power/water strategy and
  classify each surviving parcel as a turnkey data center, powered shell,
  infill fulfillment hub, or reject.

All physical quantities (acreage, miles, MW) are exact
:class:`decimal.Decimal` values; floats are only converted through their
string form. Missing power figures stay ``None`` and are surfaced as
``MISSING_POWER_DATA`` - they are never defaulted.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Annotated, Any, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

__all__ = [
    "MAX_DISTANCE_TO_SUBSTATION_MILES",
    "MAX_LEASE_EXPIRATION_MONTHS",
    "MICROGRID_TRIGGER_MONTHS",
    "MIN_ACREAGE",
    "MIN_DC_ACREAGE",
    "CoolingStrategy",
    "CorpusIssue",
    "CorpusSection",
    "ExactDecimal",
    "NonBlankStr",
    "NonNegativeDecimal",
    "ParcelAssessment",
    "ParcelInput",
    "SiteClassification",
    "SiteDocType",
    "SiteDocument",
    "SynthesizedCorpus",
    "TriageFlag",
    "TriageReport",
    "WaterStatus",
]

#: Hard-filter thresholds (Stage 1).
MIN_ACREAGE = Decimal("10.0")
MAX_LEASE_EXPIRATION_MONTHS = 36
MAX_DISTANCE_TO_SUBSTATION_MILES = Decimal("3.0")

#: A data center (rather than infill) needs at least this much acreage.
MIN_DC_ACREAGE = Decimal("20.0")
#: Interconnection beyond this horizon triggers microgrid bridging.
MICROGRID_TRIGGER_MONTHS = 24


def _coerce_decimal(value: Any) -> Decimal:
    """Exact decimal for a raw value; booleans and non-finite values rejected."""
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
NonNegativeDecimal = Annotated[ExactDecimal, Field(ge=0)]
NonBlankStr = Annotated[str, Field(min_length=1)]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WaterStatus(str, Enum):
    """Water availability for cooling at the parcel."""

    ADEQUATE = "ADEQUATE"
    CONSTRAINED = "CONSTRAINED"
    MORATORIUM = "MORATORIUM"


class CoolingStrategy(str, Enum):
    """Deterministic cooling strategy implied by the water status."""

    EVAPORATIVE = "EVAPORATIVE"
    HYBRID = "HYBRID"
    CLOSED_LOOP_AIR_COOLED = "CLOSED_LOOP_AIR_COOLED"


class SiteClassification(str, Enum):
    """Stage 2 outcome for a parcel."""

    TURNKEY_DC = "TURNKEY_DC"
    POWERED_SHELL = "POWERED_SHELL"
    INFILL_FULFILLMENT_HUB = "INFILL_FULFILLMENT_HUB"
    REJECT = "REJECT"


class TriageFlag(str, Enum):
    """Machine-readable reasons attached to an assessment."""

    HARD_FILTER_FAILED = "HARD_FILTER_FAILED"
    WATER_MORATORIUM = "WATER_MORATORIUM"
    MICROGRID_BRIDGE_REQUIRED = "MICROGRID_BRIDGE_REQUIRED"
    POWER_DEFICIT = "POWER_DEFICIT"
    INFILL_FALLBACK = "INFILL_FALLBACK"
    MISSING_POWER_DATA = "MISSING_POWER_DATA"


class ParcelInput(_Base):
    """One candidate parcel entering the funnel."""

    parcel_id: NonBlankStr
    acreage: NonNegativeDecimal
    lease_expiration_months: Annotated[int, Field(ge=0)]
    distance_to_substation_miles: NonNegativeDecimal
    estimated_interconnection_months: Annotated[int, Field(ge=0)]
    water_status: WaterStatus
    requested_it_load_mw: NonNegativeDecimal | None = None
    available_substation_capacity_mw: NonNegativeDecimal | None = None


class ParcelAssessment(_Base):
    """Deterministic Stage 2 output for one parcel."""

    parcel_id: NonBlankStr
    passed_hard_filters: bool
    classification: SiteClassification
    cooling_strategy: CoolingStrategy | None = None
    microgrid_bridge_mw: ExactDecimal | None = None
    power_deficit_mw: ExactDecimal | None = None
    flags: list[TriageFlag] = Field(default_factory=list)
    reason: NonBlankStr

    @model_validator(mode="after")
    def _rejected_parcels_failed_stage_one(self) -> Self:
        if not self.passed_hard_filters and self.classification is not SiteClassification.REJECT:
            raise ValueError("parcels that failed Stage 1 must be classified REJECT")
        return self


class TriageReport(_Base):
    """Full funnel output for one batch of parcels."""

    generated_at: datetime
    total_parcels: Annotated[int, Field(ge=0)]
    passed_hard_filters: Annotated[int, Field(ge=0)]
    assessments: list[ParcelAssessment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _counts_match_the_assessments(self) -> Self:
        if self.total_parcels != len(self.assessments):
            raise ValueError(
                f"total_parcels {self.total_parcels} does not match "
                f"{len(self.assessments)} assessments"
            )
        passed = sum(1 for assessment in self.assessments if assessment.passed_hard_filters)
        if self.passed_hard_filters != passed:
            raise ValueError(
                f"passed_hard_filters {self.passed_hard_filters} does not match "
                f"{passed} passing assessments"
            )
        return self

    @property
    def rejected(self) -> list[ParcelAssessment]:
        return [
            assessment
            for assessment in self.assessments
            if assessment.classification is SiteClassification.REJECT
        ]

    @property
    def counts_by_classification(self) -> dict[SiteClassification, int]:
        counts = {classification: 0 for classification in SiteClassification}
        for assessment in self.assessments:
            counts[assessment.classification] += 1
        return counts


# ---------------------------------------------------------------------------
# Long-context site corpus
# ---------------------------------------------------------------------------


class SiteDocType(str, Enum):
    """Document classes packed into the long-context site corpus."""

    ZONING = "ZONING"
    WATER = "WATER"
    UTILITY_QUEUE = "UTILITY_QUEUE"
    ENVIRONMENTAL = "ENVIRONMENTAL"
    OTHER = "OTHER"


class SiteDocument(_Base):
    """One site document to be packed into the corpus."""

    doc_id: NonBlankStr
    doc_type: SiteDocType
    title: NonBlankStr
    page_count: Annotated[int, Field(ge=1)]
    text: str | None = None
    token_estimate: Annotated[int, Field(ge=0)] | None = None


class CorpusIssue(_Base):
    """A deterministic problem found while synthesizing the corpus."""

    code: NonBlankStr
    message: NonBlankStr
    doc_id: str | None = None
    doc_type: SiteDocType | None = None


class CorpusSection(_Base):
    """All packed documents of one type, in corpus order."""

    doc_type: SiteDocType
    doc_ids: list[NonBlankStr] = Field(default_factory=list)
    token_estimate: Annotated[int, Field(ge=0)] = 0


class SynthesizedCorpus(_Base):
    """Ordered, budgeted document corpus ready for the long-context model."""

    parcel_id: NonBlankStr
    documents: list[SiteDocument] = Field(default_factory=list)
    sections: list[CorpusSection] = Field(default_factory=list)
    total_token_estimate: Annotated[int, Field(ge=0)] = 0
    omitted_doc_ids: list[str] = Field(default_factory=list)
    truncated_doc_ids: list[str] = Field(default_factory=list)
    issues: list[CorpusIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sections_describe_documents(self) -> Self:
        known = {document.doc_id for document in self.documents}
        for section in self.sections:
            unknown = sorted(set(section.doc_ids) - known)
            if unknown:
                raise ValueError(f"corpus section references unknown documents: {unknown}")
        section_total = sum(section.token_estimate for section in self.sections)
        if section_total != self.total_token_estimate:
            raise ValueError(
                f"section token estimates sum to {section_total}, "
                f"not total_token_estimate {self.total_token_estimate}"
            )
        return self

    @property
    def missing_doc_types(self) -> list[SiteDocType]:
        return [
            issue.doc_type
            for issue in self.issues
            if issue.code == "MISSING_DOCUMENT" and issue.doc_type is not None
        ]
