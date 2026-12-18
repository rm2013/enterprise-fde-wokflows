"""Tests for the injectable long-context client."""

from __future__ import annotations

import json
import os

import pytest
from draw_auditor.ingest.binder_assembler import assemble_binder, render_binder_xml
from draw_auditor.models.draw_schemas import DrawDocType, DrawDocument
from draw_auditor.services.long_context_client import (
    LongContextClient,
    LongContextError,
    prepare_binder_prompt,
    prepare_prompt,
)


def test_100k_tokens_route_to_long_context():
    seen: dict[str, object] = {}

    def chat(client, model, messages):
        seen["model"] = model
        seen["messages"] = messages
        return "audit complete"

    response = LongContextClient(chat=chat).complete("x" * 400_000, system="You audit draws.")
    assert response.route_tier == "LONG_CONTEXT"
    assert response.estimated_tokens == 100_000
    assert response.content == "audit complete"
    assert seen["messages"][0] == {"role": "system", "content": "You audit draws."}
    assert seen["messages"][1]["role"] == "user"


def test_short_prompt_routes_to_standard():
    response = LongContextClient(chat=lambda client, model, messages: "ok").complete(
        "short prompt"
    )
    assert response.route_tier == "STANDARD"
    assert response.estimated_tokens == 3


def test_blank_prompt_is_rejected():
    with pytest.raises(ValueError):
        LongContextClient(chat=lambda client, model, messages: "ok").complete("   ")


def test_empty_model_content_raises():
    with pytest.raises(LongContextError):
        LongContextClient(chat=lambda client, model, messages: "   ").complete("prompt")


def test_audit_binder_renders_xml_and_routes_on_binder_tokens():
    seen: dict[str, str] = {}

    def chat(client, model, messages):
        seen["prompt"] = messages[-1]["content"]
        return "findings"

    binder = assemble_binder(
        [
            DrawDocument(
                doc_id="contract-01",
                doc_type=DrawDocType.MASTER_CONTRACT,
                title="Prime contract",
                page_count=2,
                text="x" * 400_000,
            )
        ],
        project_id="PROJ-1",
        draw_number=3,
        required_doc_types=(),
    )
    response = LongContextClient(chat=chat).audit_binder(binder, "Audit this draw.")
    assert response.route_tier == "LONG_CONTEXT"
    assert (
        '<document id="contract-01" type="MASTER_CONTRACT" page="2">'
        in seen["prompt"]
    )


def test_time_and_cost_limits_come_from_env(monkeypatch):
    monkeypatch.setenv("LONG_CONTEXT_TIMEOUT_SECONDS", "42.5")
    monkeypatch.setenv("LONG_CONTEXT_MAX_OUTPUT_TOKENS", "1234")
    client = LongContextClient(chat=lambda client, model, messages: "ok")
    assert client.timeout_seconds == 42.5
    assert client.max_output_tokens == 1234


def test_explicit_limits_override_env(monkeypatch):
    monkeypatch.setenv("LONG_CONTEXT_TIMEOUT_SECONDS", "42.5")
    monkeypatch.setenv("LONG_CONTEXT_MAX_OUTPUT_TOKENS", "1234")
    client = LongContextClient(
        chat=lambda client, model, messages: "ok",
        timeout_seconds=7,
        max_output_tokens=64,
    )
    assert client.timeout_seconds == 7
    assert client.max_output_tokens == 64


def test_invalid_limit_env_is_rejected(monkeypatch):
    monkeypatch.setenv("LONG_CONTEXT_TIMEOUT_SECONDS", "soon")
    with pytest.raises(ValueError):
        LongContextClient(chat=lambda client, model, messages: "ok")


def test_3_7m_token_binder_routes_long_context_within_4m_window():
    binder = assemble_binder(
        [
            DrawDocument(
                doc_id="contract-01",
                doc_type=DrawDocType.MASTER_CONTRACT,
                title="Prime contract",
                page_count=1,
                text="x" * (3_700_000 * 4),
            )
        ],
        project_id="PROJ-1",
        draw_number=3,
        required_doc_types=(),
    )
    assert binder.total_token_estimate == 3_700_000
    assert binder.route_tier == "LONG_CONTEXT"
    assert binder.is_complete


@pytest.mark.skipif(
    os.getenv("RUN_LONG_CONTEXT_INTEGRATION") != "1",
    reason=(
        "set RUN_LONG_CONTEXT_INTEGRATION=1 plus LONG_CONTEXT_BASE_URL, "
        "LONG_CONTEXT_API_KEY and LONG_CONTEXT_MODEL to run the live 3.7M-token test"
    ),
)
def test_live_3_7m_token_completion():
    """Opt-in smoke test against the real long-context endpoint (slow, costly)."""
    response = LongContextClient().complete("x" * (3_700_000 * 4))
    assert response.route_tier == "LONG_CONTEXT"
    assert response.content


def test_prepare_binder_prompt_writes_inspectable_files(tmp_path):
    binder = assemble_binder(
        [
            DrawDocument(
                doc_id="contract-01",
                doc_type=DrawDocType.MASTER_CONTRACT,
                title="Prime contract",
                page_count=2,
                text="contract terms",
            )
        ],
        project_id="PROJ-1",
        draw_number=3,
        required_doc_types=(),
    )
    prepared = prepare_binder_prompt(
        binder, "Audit this draw.", directory=tmp_path, stem="draw-03"
    )
    assert prepared.prompt_path == tmp_path / "draw-03.prompt.txt"
    assert prepared.binder_path is not None
    assert prepared.binder_path.read_text(encoding="utf-8") == render_binder_xml(binder)
    assert prepared.prompt.startswith("Audit this draw.")
    assert prepared.manifest_path is not None
    manifest = json.loads(prepared.manifest_path.read_text(encoding="utf-8"))
    assert manifest["project_id"] == "PROJ-1"
    assert manifest["draw_number"] == 3
    assert manifest["route_tier"] == "STANDARD"
    assert "api_key" not in manifest


def test_complete_prepared_sends_the_saved_prompt(tmp_path):
    seen: dict[str, str] = {}

    def chat(client, model, messages):
        seen["prompt"] = messages[-1]["content"]
        return "ok"

    prepared = prepare_prompt("saved prompt", directory=tmp_path)
    response = LongContextClient(chat=chat).complete_prepared(prepared)
    assert seen["prompt"] == "saved prompt"
    assert response.content == "ok"
    assert response.estimated_tokens == 3
