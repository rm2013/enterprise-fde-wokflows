"""Tests for deterministic long-context corpus synthesis."""

from __future__ import annotations

from xml.etree import ElementTree

import pytest
from site_triage.models.triage_schemas import SiteDocType, SiteDocument
from site_triage.services.corpus_synthesizer import (
    render_corpus_xml,
    synthesize_corpus,
)


def doc(
    doc_id: str,
    doc_type: SiteDocType,
    *,
    text: str | None = "x" * 40,
    token_estimate: int | None = None,
    page_count: int = 2,
) -> SiteDocument:
    return SiteDocument(
        doc_id=doc_id,
        doc_type=doc_type,
        title=f"{doc_type.value} {doc_id}",
        page_count=page_count,
        text=text,
        token_estimate=token_estimate,
    )


def test_documents_are_ordered_by_precedence_then_id():
    corpus = synthesize_corpus(
        [
            doc("zz-other", SiteDocType.OTHER),
            doc("uq-01", SiteDocType.UTILITY_QUEUE),
            doc("z-02", SiteDocType.ZONING),
            doc("z-01", SiteDocType.ZONING),
        ],
        parcel_id="P-1",
        required_doc_types=(),
    )
    assert [document.doc_id for document in corpus.documents] == [
        "z-01",
        "z-02",
        "uq-01",
        "zz-other",
    ]
    assert [section.doc_type for section in corpus.sections] == [
        SiteDocType.ZONING,
        SiteDocType.UTILITY_QUEUE,
        SiteDocType.OTHER,
    ]


def test_documents_are_truncated_to_the_token_budget():
    corpus = synthesize_corpus(
        [doc("z-01", SiteDocType.ZONING, text="x" * 400)],  # 100 tokens
        parcel_id="P-1",
        token_budget=40,
        required_doc_types=(),
    )
    assert corpus.total_token_estimate == 40
    assert corpus.truncated_doc_ids == ["z-01"]
    assert len(corpus.documents[0].text or "") == 160
    assert any(issue.code == "DOCUMENT_TRUNCATED" for issue in corpus.issues)


def test_documents_beyond_the_budget_are_omitted():
    corpus = synthesize_corpus(
        [
            doc("other-a", SiteDocType.OTHER, text="x" * 200),  # 50 tokens
            doc("other-b", SiteDocType.OTHER, text="x" * 200),  # 50 tokens
        ],
        parcel_id="P-1",
        token_budget=50,
        required_doc_types=(),
    )
    assert [document.doc_id for document in corpus.documents] == ["other-a"]
    assert corpus.omitted_doc_ids == ["other-b"]
    assert any(issue.code == "TOKEN_BUDGET_EXHAUSTED" for issue in corpus.issues)


def test_missing_required_categories_are_reported():
    corpus = synthesize_corpus([], parcel_id="P-1")
    assert corpus.missing_doc_types == [
        SiteDocType.ZONING,
        SiteDocType.WATER,
        SiteDocType.UTILITY_QUEUE,
    ]


def test_explicit_token_estimate_wins():
    corpus = synthesize_corpus(
        [doc("z-01", SiteDocType.ZONING, text="xxxx", token_estimate=99)],
        parcel_id="P-1",
        token_budget=100,
        required_doc_types=(),
    )
    assert corpus.total_token_estimate == 99


def test_identical_duplicates_collapse_and_conflicts_raise():
    identical = doc("z-01", SiteDocType.ZONING)
    corpus = synthesize_corpus(
        [identical, identical], parcel_id="P-1", required_doc_types=()
    )
    assert len(corpus.documents) == 1
    assert any(issue.code == "DUPLICATE_DOCUMENT" for issue in corpus.issues)

    with pytest.raises(ValueError):
        synthesize_corpus(
            [
                doc("z-01", SiteDocType.ZONING, text="aa"),
                doc("z-01", SiteDocType.ZONING, text="bb"),
            ],
            parcel_id="P-1",
            required_doc_types=(),
        )


def test_render_corpus_xml_is_escaped_and_structured():
    corpus = synthesize_corpus(
        [doc("z-01", SiteDocType.ZONING, text="zoning <rule> & map", page_count=5)],
        parcel_id="P-1",
        required_doc_types=(),
    )
    root = ElementTree.fromstring(render_corpus_xml(corpus))
    assert root.get("parcel_id") == "P-1"
    (element,) = root.findall(".//document")
    assert element.get("id") == "z-01"
    assert element.get("type") == "ZONING"
    assert element.get("page") == "5"
    assert element.text.strip() == "zoning <rule> & map"
