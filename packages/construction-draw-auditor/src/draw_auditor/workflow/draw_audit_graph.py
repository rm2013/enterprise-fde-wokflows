"""Deterministic audit graph for a construction draw package.

The graph wires the three deterministic stages of the workflow together:

``INGEST`` -> ``RECONCILE`` -> ``GATE``

* **INGEST** assembles the long-context binder (only when raw documents are
  supplied) and records token routing and document completeness.
* **RECONCILE** runs the ledger reconciler over the structured draw package.
* **GATE** converts the reconciliation decision plus binder completeness
  into a single approval action for the downstream system of record.

No LLM is invoked here; extraction happens upstream and everything in this
module is pure Python with exact Decimal arithmetic.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from draw_auditor.ingest.binder_assembler import (
    DEFAULT_REQUIRED_DOC_TYPES,
    LONG_CONTEXT_TOKEN_THRESHOLD,
    MAX_CONTEXT_TOKENS,
    assemble_binder,
)
from draw_auditor.models.draw_schemas import (
    DrawBinder,
    DrawDecision,
    DrawDocType,
    DrawDocument,
    DrawPackage,
    ReconciliationReport,
)
from draw_auditor.services.ledger_reconciler import reconcile_draw

__all__ = [
    "ApprovalAction",
    "AuditStage",
    "DrawAuditGraph",
    "DrawAuditResult",
    "run_draw_audit",
]


class AuditStage(str, Enum):
    """Stages executed by the graph, in order."""

    INGEST = "INGEST"
    RECONCILE = "RECONCILE"
    GATE = "GATE"


class ApprovalAction(str, Enum):
    """Final action handed to the ERP / system of record."""

    APPROVE = "APPROVE"
    HOLD_FOR_RFI = "HOLD_FOR_RFI"
    HOLD_FOR_BINDER = "HOLD_FOR_BINDER"
    REJECT = "REJECT"


@dataclass(frozen=True)
class DrawAuditResult:
    """Outcome of one graph run."""

    report: ReconciliationReport
    binder: DrawBinder | None
    action: ApprovalAction
    stages: tuple[AuditStage, ...]


class DrawAuditGraph:
    """Runs ingest, reconciliation and the approval gate deterministically."""

    def __init__(
        self,
        *,
        required_doc_types: tuple[DrawDocType, ...] = DEFAULT_REQUIRED_DOC_TYPES,
        long_context_threshold: int = LONG_CONTEXT_TOKEN_THRESHOLD,
        max_context_tokens: int = MAX_CONTEXT_TOKENS,
    ) -> None:
        self._required_doc_types = required_doc_types
        self._long_context_threshold = long_context_threshold
        self._max_context_tokens = max_context_tokens

    def run(
        self,
        package: DrawPackage,
        documents: Iterable[DrawDocument] | None = None,
        *,
        generated_at: datetime | None = None,
    ) -> DrawAuditResult:
        """Execute the graph for one draw package.

        ``documents`` is optional: when omitted the graph reconciles the
        structured package only and no binder is produced.
        """
        stages: list[AuditStage] = []
        binder: DrawBinder | None = None

        if documents is not None:
            binder = assemble_binder(
                documents,
                project_id=package.project_id,
                draw_number=package.draw_number,
                required_doc_types=self._required_doc_types,
                long_context_threshold=self._long_context_threshold,
                max_context_tokens=self._max_context_tokens,
            )
            stages.append(AuditStage.INGEST)

        report = reconcile_draw(package, generated_at=generated_at)
        stages.append(AuditStage.RECONCILE)

        action = self._gate(report, binder)
        stages.append(AuditStage.GATE)
        return DrawAuditResult(
            report=report, binder=binder, action=action, stages=tuple(stages)
        )

    @staticmethod
    def _gate(
        report: ReconciliationReport, binder: DrawBinder | None
    ) -> ApprovalAction:
        """Map report + binder state to one approval action.

        A rejected draw is rejected even with an incomplete binder; an
        otherwise clean draw is held when the binder cannot be audited.
        """
        if report.decision is DrawDecision.REJECTED:
            return ApprovalAction.REJECT
        if binder is not None and not binder.is_complete:
            return ApprovalAction.HOLD_FOR_BINDER
        if report.decision is DrawDecision.HOLD_FOR_RFI:
            return ApprovalAction.HOLD_FOR_RFI
        return ApprovalAction.APPROVE


def run_draw_audit(
    package: DrawPackage,
    documents: Iterable[DrawDocument] | None = None,
    *,
    generated_at: datetime | None = None,
) -> DrawAuditResult:
    """Convenience wrapper running the default graph configuration."""
    return DrawAuditGraph().run(package, documents, generated_at=generated_at)
