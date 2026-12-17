"""Deterministic synthesis of the long-context site corpus.

Packs zoning, water, utility-queue and other site documents into one
ordered XML corpus inside a token budget. Documents are ordered by category
precedence, then id, and truncated deterministically when the budget is
exceeded; documents that no longer fit are omitted and listed explicitly.
Missing required categories are surfaced instead of invented.

No LLM is called here: this prepares the corpus that the long-context model
reads, and every token count is derived from text length (or an explicit
estimate supplied by ingest).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from xml.sax.saxutils import escape, quoteattr

from site_triage.models.triage_schemas import (
    CorpusIssue,
    CorpusSection,
    SiteDocType,
    SiteDocument,
    SynthesizedCorpus,
)

__all__ = [
    "DEFAULT_REQUIRED_DOC_TYPES",
    "DEFAULT_TOKEN_BUDGET",
    "DOC_TYPE_PRECEDENCE",
    "estimate_tokens",
    "render_corpus_xml",
    "synthesize_corpus",
]

#: Deterministic corpus order: legal/water/utility evidence first.
DOC_TYPE_PRECEDENCE: tuple[SiteDocType, ...] = (
    SiteDocType.ZONING,
    SiteDocType.WATER,
    SiteDocType.UTILITY_QUEUE,
    SiteDocType.ENVIRONMENTAL,
    SiteDocType.OTHER,
)

#: Documents needed for a complete site synthesis.
DEFAULT_REQUIRED_DOC_TYPES: tuple[SiteDocType, ...] = (
    SiteDocType.ZONING,
    SiteDocType.WATER,
    SiteDocType.UTILITY_QUEUE,
)

#: Default packing budget (well inside the 1M-3.5M token long-context window).
DEFAULT_TOKEN_BUDGET = 1_000_000

_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: one token per four characters, rounded up."""
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


def _precedence(doc_type: SiteDocType) -> int:
    return DOC_TYPE_PRECEDENCE.index(doc_type)


def _deduplicate(
    documents: Iterable[SiteDocument],
) -> tuple[list[SiteDocument], list[CorpusIssue]]:
    unique: dict[str, SiteDocument] = {}
    issues: list[CorpusIssue] = []
    for document in documents:
        existing = unique.get(document.doc_id)
        if existing is None:
            unique[document.doc_id] = document
            continue
        if existing != document:
            raise ValueError(
                f"conflicting duplicate document id {document.doc_id!r}: "
                "the same id carries different content and cannot be synthesized "
                "deterministically"
            )
        issues.append(
            CorpusIssue(
                code="DUPLICATE_DOCUMENT",
                message=f"Document {document.doc_id!r} was supplied more than once; kept one copy.",
                doc_id=document.doc_id,
                doc_type=document.doc_type,
            )
        )
    return list(unique.values()), issues


def synthesize_corpus(
    documents: Iterable[SiteDocument],
    *,
    parcel_id: str,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    required_doc_types: tuple[SiteDocType, ...] = DEFAULT_REQUIRED_DOC_TYPES,
) -> SynthesizedCorpus:
    """Pack ``documents`` into ``token_budget`` tokens, deterministically.

    Raises ``ValueError`` for a negative budget or conflicting duplicate ids.
    Unavailable text, truncation, budget exhaustion and missing required
    categories are reported as issues on the corpus.
    """
    if token_budget < 0:
        raise ValueError("token_budget must be non-negative")

    unique, issues = _deduplicate(documents)
    ordered = sorted(
        unique, key=lambda document: (_precedence(document.doc_type), document.doc_id)
    )

    packed: list[SiteDocument] = []
    section_ids: dict[SiteDocType, list[str]] = {}
    section_tokens: dict[SiteDocType, int] = {}
    omitted: list[str] = []
    truncated: list[str] = []
    remaining = token_budget

    for document in ordered:
        text = document.text
        if text is None or not text.strip():
            issues.append(
                CorpusIssue(
                    code="DOCUMENT_TEXT_UNAVAILABLE",
                    message=f"Document {document.doc_id!r} has no extracted text.",
                    doc_id=document.doc_id,
                    doc_type=document.doc_type,
                )
            )
            continue
        cost = (
            document.token_estimate
            if document.token_estimate is not None
            else estimate_tokens(text)
        )
        if remaining <= 0:
            omitted.append(document.doc_id)
            continue
        if cost <= remaining:
            packed_document = document
        else:
            # Keep whole characters: one token is four characters by contract.
            max_chars = remaining * _CHARS_PER_TOKEN
            packed_document = document.model_copy(
                update={"text": text[:max_chars], "token_estimate": remaining}
            )
            truncated.append(document.doc_id)
            issues.append(
                CorpusIssue(
                    code="DOCUMENT_TRUNCATED",
                    message=(
                        f"Document {document.doc_id!r} was truncated to the remaining "
                        f"{remaining} token budget."
                    ),
                    doc_id=document.doc_id,
                    doc_type=document.doc_type,
                )
            )
            cost = remaining
        packed.append(packed_document)
        section_ids.setdefault(document.doc_type, []).append(document.doc_id)
        section_tokens[document.doc_type] = section_tokens.get(document.doc_type, 0) + cost
        remaining -= cost

    if omitted:
        issues.append(
            CorpusIssue(
                code="TOKEN_BUDGET_EXHAUSTED",
                message=(
                    f"Token budget exhausted; omitted {len(omitted)} document(s): "
                    f"{', '.join(omitted)}."
                ),
            )
        )
    for doc_type in required_doc_types:
        if doc_type not in section_ids:
            issues.append(
                CorpusIssue(
                    code="MISSING_DOCUMENT",
                    message=f"Required {doc_type.value} document is missing from the corpus.",
                    doc_type=doc_type,
                )
            )

    sections = [
        CorpusSection(
            doc_type=doc_type,
            doc_ids=section_ids[doc_type],
            token_estimate=section_tokens[doc_type],
        )
        for doc_type in DOC_TYPE_PRECEDENCE
        if doc_type in section_ids
    ]
    return SynthesizedCorpus(
        parcel_id=parcel_id,
        documents=packed,
        sections=sections,
        total_token_estimate=sum(section_tokens.values()),
        omitted_doc_ids=omitted,
        truncated_doc_ids=truncated,
        issues=issues,
    )


def render_corpus_xml(corpus: SynthesizedCorpus) -> str:
    """Render the synthesized corpus as deterministic, escaped XML."""
    documents = {document.doc_id: document for document in corpus.documents}
    lines = [
        (
            f"<corpus parcel_id={quoteattr(corpus.parcel_id)} "
            f"total_tokens=\"{corpus.total_token_estimate}\">"
        )
    ]
    for section in corpus.sections:
        lines.append(f"  <section type={quoteattr(section.doc_type.value)}>")
        for doc_id in section.doc_ids:
            document = documents[doc_id]
            lines.append(
                f"    <document id={quoteattr(document.doc_id)} "
                f"type={quoteattr(document.doc_type.value)} "
                f"page=\"{document.page_count}\">"
            )
            lines.append(escape(document.text or ""))
            lines.append("    </document>")
        lines.append("  </section>")
    lines.append("</corpus>")
    return "\n".join(lines)
