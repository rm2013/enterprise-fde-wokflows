"""Tests for lease extraction and the certified facility repository."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from lease_readiness.models.contracts import FacilitySpec, SpecField
from lease_readiness.services.extractor import LeaseExtractionError, extract_lease_facts
from lease_readiness.services.facility_repo import InMemoryFacilityRepository

GENERATED_AT = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)


def spec(building_id: str = "BLDG-7", amps: object = 200) -> FacilitySpec:
    return FacilitySpec(
        building_id=building_id,
        address="400 Industrial Way",
        certified_panel_amps=SpecField(value=amps, source_doc_id="facility-spec"),
        certified_clear_height_ft=SpecField(value=10, source_doc_id="facility-spec"),
    )


def payload(document_id: str = "lease-001") -> dict:
    citation = {
        "source_doc_id": document_id,
        "page_number": 4,
        "evidence_span": "Tenant requests four EV chargers.",
    }
    return {
        "requested_ev_chargers": {"value": 4, "citation": citation},
        "lease_stated_panel_amps": {"value": 200, "citation": citation},
        "clear_height_ft": {"value": 10, "citation": citation},
        "required_clear_height_ft": {"value": 8, "citation": citation},
        "extraction_confidence": "0.95",
    }


class TestFacilityRepository:
    def test_missing_building_is_none_not_invented(self):
        repo = InMemoryFacilityRepository()
        assert repo.get("BLDG-404") is None
        with pytest.raises(KeyError, match="MISSING_DATA"):
            repo.require("BLDG-404")

    def test_upsert_get_and_list(self):
        repo = InMemoryFacilityRepository([spec("BLDG-9"), spec("BLDG-7")])
        assert repo.list_buildings() == ["BLDG-7", "BLDG-9"]
        assert repo.require("BLDG-7").certified_panel_amps.value == 200
        repo.upsert(spec("BLDG-7", amps=400))
        assert repo.get("BLDG-7").certified_panel_amps.value == 400


class TestLeaseExtractor:
    def test_extracts_validated_facts_with_deterministic_metadata(self):
        seen: dict[str, object] = {}

        def chat(client, model, messages):
            seen["model"] = model
            seen["messages"] = messages
            return json.dumps(payload())

        facts = extract_lease_facts(
            "lease text",
            lease_id="lease-001",
            document_id="lease-001",
            extracted_at=GENERATED_AT,
            chat=chat,
        )
        assert facts.lease_id == "lease-001"
        assert facts.requested_ev_chargers.value == 4
        assert facts.extraction_confidence == Decimal("0.95")
        assert facts.meta.model == seen["model"]
        assert facts.meta.extracted_at == GENERATED_AT
        assert facts.meta.document_token_estimate == 3
        assert "lease-001" in seen["messages"][1]["content"]

    def test_accepts_a_markdown_fenced_json_object(self):
        fenced = f"```json\n{json.dumps(payload())}\n```"
        facts = extract_lease_facts(
            "lease text",
            lease_id="lease-001",
            document_id="lease-001",
            extracted_at=GENERATED_AT,
            chat=lambda client, model, messages: fenced,
        )
        assert facts.lease_id == "lease-001"

    def test_unusable_json_raises(self):
        with pytest.raises(LeaseExtractionError):
            extract_lease_facts(
                "lease text",
                lease_id="lease-001",
                document_id="lease-001",
                chat=lambda client, model, messages: "not json",
            )

    def test_citation_must_match_the_document_id(self):
        bad = payload(document_id="lease-999")
        with pytest.raises(LeaseExtractionError):
            extract_lease_facts(
                "lease text",
                lease_id="lease-001",
                document_id="lease-001",
                chat=lambda client, model, messages: json.dumps(bad),
            )

    def test_blank_document_is_rejected(self):
        with pytest.raises(ValueError):
            extract_lease_facts(
                "   ",
                lease_id="lease-001",
                document_id="lease-001",
                chat=lambda client, model, messages: json.dumps(payload()),
            )
