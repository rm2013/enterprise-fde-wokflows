"""Typed contracts for the HITL workflow console.

The console is workflow-agnostic: an adapter turns a domain payload into a
:class:`WorkflowRun` (decision, findings, RFIs, metrics, resolvable fields)
and the console layers case state and human actions on top of it.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ActionKind",
    "ActionRequest",
    "CaseDetail",
    "CaseEvent",
    "CaseRecord",
    "CaseStatus",
    "CaseSummary",
    "EvidenceView",
    "FindingView",
    "HitlAction",
    "RfiView",
    "RoutingView",
    "WorkflowRun",
    "WorkflowSummary",
    "WorkflowType",
]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WorkflowType(str, Enum):
    FACILITY_READINESS = "FACILITY_READINESS"
    DRAW_AUDIT = "DRAW_AUDIT"
    SITE_TRIAGE = "SITE_TRIAGE"


class CaseStatus(str, Enum):
    OPEN = "OPEN"
    NEEDS_HITL = "NEEDS_HITL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    AUTO_REJECTED = "AUTO_REJECTED"


class ActionKind(str, Enum):
    RESOLVE = "RESOLVE"
    VERIFY = "VERIFY"
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    REOPEN = "REOPEN"


class CaseEvent(_Base):
    """One entry in a case's audit trail."""

    at: datetime
    actor: str = "system"
    action: str
    detail: str


class CaseRecord(_Base):
    """Persisted state of one workflow case."""

    case_id: str
    workflow_type: WorkflowType
    title: str
    status: CaseStatus
    payload: dict[str, Any]
    events: list[CaseEvent] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class EvidenceView(_Base):
    """Verbatim source snippet backing a finding or RFI.

    The first four fields are the machine citation; the remaining fields are
    the reviewer-facing preview rendered in the evidence drawer.
    """

    label: str
    source_doc_id: str
    page_number: int
    evidence_span: str
    source_doc_name: str | None = None
    section_label: str | None = None
    highlighted_span: str | None = None
    surrounding_page_text: str | None = None


class RoutingView(_Base):
    """Model-routing decision shown in the console header."""

    tier: str
    model: str
    estimated_tokens: int


class FindingView(_Base):
    """Display-ready finding from any workflow."""

    rule_id: str
    subject: str | None = None
    status: str
    severity: str
    message: str
    expected: str | None = None
    observed: str | None = None
    evidence: EvidenceView | None = None
    #: Optional domain ordering; lower ranks are shown first. Adapters set it
    #: when the workflow's reading order differs from exceptions-first.
    sort_rank: int | None = None


class RfiView(_Base):
    """Display-ready request for information."""

    rfi_id: str
    rule_id: str
    subject: str | None = None
    question: str
    missing_fields: list[str] = Field(default_factory=list)
    evidence: EvidenceView | None = None


class HitlAction(_Base):
    """An action a reviewer can take on a case."""

    action_id: str
    label: str
    kind: ActionKind
    field: str | None = None
    description: str = ""
    requires_value: bool = True


class WorkflowRun(_Base):
    """Normalized adapter output for one execution of a workflow."""

    decision: str
    summary: str
    recommended_status: CaseStatus
    flags: list[str] = Field(default_factory=list)
    findings: list[FindingView] = Field(default_factory=list)
    rfis: list[RfiView] = Field(default_factory=list)
    metrics: dict[str, str] = Field(default_factory=dict)
    resolve_fields: list[str] = Field(default_factory=list)
    summary_line: str = ""
    evidence: list[EvidenceView] = Field(default_factory=list)
    routing: RoutingView | None = None
    approve_label: str = "Approve"
    reject_label: str = "Reject"


class CaseSummary(_Base):
    """Compact row for the dashboard."""

    case_id: str
    workflow_type: WorkflowType
    title: str
    status: CaseStatus
    decision: str
    summary: str
    summary_line: str
    updated_at: datetime


class CaseDetail(_Base):
    """Full workflow screen payload."""

    case: CaseRecord
    run: WorkflowRun
    actions: list[HitlAction] = Field(default_factory=list)


class WorkflowSummary(_Base):
    """Registry entry describing one configurable workflow."""

    workflow_type: WorkflowType
    case_count: int


class ActionRequest(_Base):
    """Body of ``POST /api/cases/{id}/actions``."""

    action: ActionKind
    field: str | None = None
    value: str | None = None
    #: VERIFY only: field -> confirmed ground-truth value.
    values: dict[str, str] | None = None
    #: VERIFY only: source page the reviewer confirmed.
    page_number: int | None = None
    note: str | None = None
