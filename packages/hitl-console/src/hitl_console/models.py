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
    "FindingView",
    "HitlAction",
    "RfiView",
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


class ActionKind(str, Enum):
    RESOLVE = "RESOLVE"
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


class FindingView(_Base):
    """Display-ready finding from any workflow."""

    rule_id: str
    subject: str | None = None
    status: str
    severity: str
    message: str
    expected: str | None = None
    observed: str | None = None


class RfiView(_Base):
    """Display-ready request for information."""

    rfi_id: str
    rule_id: str
    subject: str | None = None
    question: str
    missing_fields: list[str] = Field(default_factory=list)


class HitlAction(_Base):
    """An action a reviewer can take on a case."""

    action_id: str
    label: str
    kind: ActionKind
    field: str | None = None
    description: str = ""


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


class CaseSummary(_Base):
    """Compact row for the dashboard."""

    case_id: str
    workflow_type: WorkflowType
    title: str
    status: CaseStatus
    decision: str
    summary: str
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
    note: str | None = None
