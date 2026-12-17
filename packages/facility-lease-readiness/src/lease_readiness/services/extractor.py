"""Agentic single-document lease extraction.

A lease is a single document (<100K tokens), so it is routed to the standard
model through :func:`shared.model_router.get_routed_client`. The model
returns JSON; this module validates it into
:class:`~lease_readiness.models.contracts.ExtractedLeaseFacts` and attaches
provenance metadata deterministically - the model never controls
``model``, ``extracted_at`` or the token estimate.

The transport is injectable (``chat``) so the extraction contract can be
tested without network access.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from shared.model_router import get_routed_client

from lease_readiness.models.contracts import ExtractedLeaseFacts, ExtractionMetadata

__all__ = [
    "EXTRACTION_SYSTEM_PROMPT",
    "ChatCallable",
    "LeaseExtractionError",
    "extract_lease_facts",
]

#: ``(client, model, messages) -> content``. Injectable for offline tests.
ChatCallable = Callable[[Any, str, list[dict[str, str]]], str]


class LeaseExtractionError(ValueError):
    """Raised when the model response cannot be used as lease facts."""


EXTRACTION_SYSTEM_PROMPT = """You extract EV-charging lease facts from one lease document.

Return ONLY a JSON object with exactly these keys:
- "requested_ev_chargers": an evidence field
- "lease_stated_panel_amps": an evidence field
- "clear_height_ft": an evidence field
- "required_clear_height_ft": an evidence field
- "extraction_confidence": a decimal between 0 and 1

An evidence field is {"value": <number or null>, "citation": {
"source_doc_id": "<document id>", "page_number": <1-based page>,
"evidence_span": "<verbatim quote from that page>"}}.

Rules:
- Never guess. If the lease does not state a value, set "value" to null but
  still cite the page you checked.
- Numbers must be plain JSON numbers or numeric strings without units.
  Do not convert units.
- "extraction_confidence" reflects how certain you are of the values.
"""

_EVIDENCE_FIELDS = (
    "requested_ev_chargers",
    "lease_stated_panel_amps",
    "clear_height_ft",
    "required_clear_height_ft",
)
_CHARS_PER_TOKEN = 4


def _estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


def _default_chat(client: Any, model: str, messages: list[dict[str, str]]) -> str:
    response = client.chat.completions.create(
        model=model, messages=messages, temperature=0
    )
    return response.choices[0].message.content or ""


def _parse_json_object(content: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating a surrounding markdown code fence."""
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end < start:
        raise LeaseExtractionError("model response did not contain a JSON object")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LeaseExtractionError(f"model response was not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise LeaseExtractionError("model response JSON must be an object")
    return payload


def extract_lease_facts(
    document_text: str,
    *,
    lease_id: str,
    document_id: str,
    extracted_at: datetime | None = None,
    chat: ChatCallable | None = None,
    token_threshold: int = 100_000,
) -> ExtractedLeaseFacts:
    """Extract and validate lease facts from one document.

    Raises ``ValueError`` for blank input, :class:`LeaseExtractionError` for
    unusable model output, and pydantic ``ValidationError`` when the JSON does
    not satisfy the lease contract.
    """
    if not document_text.strip():
        raise ValueError("document_text must not be blank")
    tokens = _estimate_tokens(document_text)
    client, model, _route_tier = get_routed_client(tokens, threshold=token_threshold)
    messages = [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"lease_id: {lease_id}\ndocument_id: {document_id}\n\n{document_text}"
            ),
        },
    ]
    content = (chat or _default_chat)(client, model, messages)
    payload = _parse_json_object(content)
    payload["lease_id"] = lease_id
    payload["meta"] = ExtractionMetadata(
        model=model,
        extracted_at=extracted_at or datetime.now(UTC),
        document_token_estimate=tokens,
    )

    facts = ExtractedLeaseFacts.model_validate(payload)
    for name in _EVIDENCE_FIELDS:
        field = getattr(facts, name)
        if field.citation.source_doc_id != document_id:
            raise LeaseExtractionError(
                f"{name}: citation source_doc_id "
                f"{field.citation.source_doc_id!r} does not match document id "
                f"{document_id!r}"
            )
    return facts
