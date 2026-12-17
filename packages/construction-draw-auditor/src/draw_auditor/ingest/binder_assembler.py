"""Deterministic assembly of a construction draw binder.

The binder is the ordered, deduplicated document set handed to the
long-context audit model. It is rendered as structured XML::

    <document id="..." type="..." page="...">...</document>

so the model can attribute every fact to a document id, document type and
page count. Ordering, token accounting, deduplication and routing are pure
functions of the input documents, so two runs over the same input always
produce the same binder.

Routing mirrors :func:`shared.model_router.get_routed_client`: a binder of
``>= 100_000`` estimated tokens is routed to ``LONG_CONTEXT``, anything
smaller to ``STANDARD``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from xml.sax.saxutils import escape, quoteattr

from draw_auditor.models.draw_schemas import (
    BinderIssue,
    BinderSection,
    DrawBinder,
    DrawDocType,
    DrawDocument,
    Severity,
    is_missing,
)

__all__ = [
    "DEFAULT_REQUIRED_DOC_TYPES",
    "DOC_TYPE_PRECEDENCE",
    "LONG_CONTEXT_TOKEN_THRESHOLD",
    "MAX_CONTEXT_TOKENS",
    "assemble_binder",
    "estimate_tokens",
    "render_binder_xml",
]

#: Documents a complete draw submission must contain to be auditable.
DEFAULT_REQUIRED_DOC_TYPES: tuple[DrawDocType, ...] = (
    DrawDocType.MASTER_CONTRACT,
    DrawDocType.SCHEDULE_OF_VALUES,
    DrawDocType.PAY_APPLICATION,
)

#: Deterministic binder order: governing documents first, corroborating last.
DOC_TYPE_PRECEDENCE: tuple[DrawDocType, ...] = (
    DrawDocType.MASTER_CONTRACT,
    DrawDocType.SCHEDULE_OF_VALUES,
    DrawDocType.PAY_APPLICATION,
    DrawDocType.CHANGE_ORDER,
    DrawDocType.LIEN_WAIVER,
    DrawDocType.VENDOR_LEDGER,
    DrawDocType.OTHER,
)

#: At or above this estimate the workload routes to the long-context model.
#: Must stay equal to the default threshold of ``get_routed_client``.
LONG_CONTEXT_TOKEN_THRESHOLD = 100_000
#: Context window assumed for the long-context endpoint in this package.
#: AGENTS.md routes 500K-4M token audits to the 4M-token long-context model.
MAX_CONTEXT_TOKENS = 4_000_000

_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: one token per four characters, rounded up."""
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


def _precedence(doc_type: DrawDocType) -> int:
    return DOC_TYPE_PRECEDENCE.index(doc_type)


def _deduplicate(
    documents: Iterable[DrawDocument],
) -> tuple[list[DrawDocument], list[BinderIssue]]:
    """Collapse identical duplicates; reject conflicting ones."""
    unique: dict[str, DrawDocument] = {}
    issues: list[BinderIssue] = []
    for document in documents:
        existing = unique.get(document.doc_id)
        if existing is None:
            unique[document.doc_id] = document
            continue
        if existing != document:
            raise ValueError(
                f"conflicting duplicate document id {document.doc_id!r}: "
                "the same id carries different content and cannot be audited deterministically"
            )
        issues.append(
            BinderIssue(
                code="DUPLICATE_DOCUMENT",
                severity=Severity.WARNING,
                message=f"Document {document.doc_id!r} was supplied more than once; kept one copy.",
                doc_id=document.doc_id,
                doc_type=document.doc_type,
            )
        )
    return list(unique.values()), issues


def _resolved_token_estimate(document: DrawDocument) -> tuple[int, list[BinderIssue]]:
    """Token estimate for one document plus any content issues."""
    issues: list[BinderIssue] = []
    text = document.text
    if text is None or is_missing(text):
        issues.append(
            BinderIssue(
                code="DOCUMENT_TEXT_UNAVAILABLE",
                severity=Severity.BLOCKER,
                message=(
                    f"Document {document.doc_id!r} has no extracted text; "
                    "the audit model cannot read it."
                ),
                doc_id=document.doc_id,
                doc_type=document.doc_type,
            )
        )
        return document.token_estimate or 0, issues
    if document.token_estimate is not None:
        return document.token_estimate, issues
    return estimate_tokens(text), issues


def assemble_binder(
    documents: Iterable[DrawDocument],
    *,
    project_id: str,
    draw_number: int,
    required_doc_types: tuple[DrawDocType, ...] = DEFAULT_REQUIRED_DOC_TYPES,
    long_context_threshold: int = LONG_CONTEXT_TOKEN_THRESHOLD,
    max_context_tokens: int = MAX_CONTEXT_TOKENS,
) -> DrawBinder:
    """Assemble the ordered binder and its manifest.

    Raises ``ValueError`` for conflicting duplicate document ids. Missing
    required documents, unavailable text and context-window overflow are
    reported as issues on the binder instead of raising, so the caller can
    still see everything that was received.
    """
    unique_documents, issues = _deduplicate(documents)
    ordered = sorted(
        unique_documents, key=lambda document: (_precedence(document.doc_type), document.doc_id)
    )

    token_estimates: dict[str, int] = {}
    for document in ordered:
        estimate, document_issues = _resolved_token_estimate(document)
        token_estimates[document.doc_id] = estimate
        issues.extend(document_issues)

    present_types = {document.doc_type for document in ordered}
    for doc_type in required_doc_types:
        if doc_type not in present_types:
            issues.append(
                BinderIssue(
                    code="MISSING_DOCUMENT",
                    severity=Severity.BLOCKER,
                    message=f"Required {doc_type.value} document is missing from the draw binder.",
                    doc_type=doc_type,
                )
            )

    sections: list[BinderSection] = []
    for doc_type in DOC_TYPE_PRECEDENCE:
        typed = [document for document in ordered if document.doc_type is doc_type]
        if not typed:
            continue
        sections.append(
            BinderSection(
                doc_type=doc_type,
                doc_ids=[document.doc_id for document in typed],
                token_estimate=sum(token_estimates[document.doc_id] for document in typed),
            )
        )

    total = sum(token_estimates.values(), 0)
    if total > max_context_tokens:
        issues.append(
            BinderIssue(
                code="CONTEXT_WINDOW_EXCEEDED",
                severity=Severity.BLOCKER,
                message=(
                    f"Binder is ~{total} tokens but the long-context window is "
                    f"{max_context_tokens} tokens; split the draw before auditing."
                ),
            )
        )

    return DrawBinder(
        project_id=project_id,
        draw_number=draw_number,
        documents=ordered,
        sections=sections,
        total_token_estimate=total,
        route_tier="LONG_CONTEXT" if total >= long_context_threshold else "STANDARD",
        issues=issues,
    )


def render_binder_xml(binder: DrawBinder) -> str:
    """Render the binder as deterministic XML in audit order.

    Each document becomes ``<document id="..." type="..." page="...">`` where
    ``page`` is the document's page count. Text is XML-escaped; documents
    without extracted text are marked explicitly instead of being omitted.
    """
    documents = {document.doc_id: document for document in binder.documents}
    lines = [
        (
            f"<binder project_id={quoteattr(binder.project_id)} "
            f"draw_number=\"{binder.draw_number}\" "
            f"total_tokens=\"{binder.total_token_estimate}\" "
            f"route={quoteattr(binder.route_tier)}>"
        )
    ]
    for section in binder.sections:
        lines.append(f"  <section type={quoteattr(section.doc_type.value)}>")
        for doc_id in section.doc_ids:
            document = documents[doc_id]
            lines.append(
                f"    <document id={quoteattr(document.doc_id)} "
                f"type={quoteattr(document.doc_type.value)} "
                f"page=\"{document.page_count}\">"
            )
            text = document.text
            if text is None or is_missing(text):
                lines.append("      [TEXT UNAVAILABLE]")
            else:
                lines.append(escape(text))
            lines.append("    </document>")
        lines.append("  </section>")
    lines.append("</binder>")
    return "\n".join(lines)
