"""OpenAI-compatible long-context client for the draw auditor.

Routing goes through :func:`shared.model_router.get_routed_client`: binders
at or above 100K estimated tokens are sent to the long-context endpoint,
smaller ones to the standard model. The actual transport is isolated behind
an injectable ``chat`` callable, so the workflow can be exercised with a fake
model in tests and never touches the network there.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shared.model_router import RouteTier, get_routed_client

from draw_auditor.ingest.binder_assembler import estimate_tokens, render_binder_xml
from draw_auditor.models.draw_schemas import DrawBinder

__all__ = [
    "ChatCallable",
    "LongContextClient",
    "LongContextError",
    "LongContextResponse",
    "PreparedPrompt",
    "prepare_binder_prompt",
    "prepare_prompt",
]

#: ``(client, model, messages) -> content``. Injectable so tests can run offline.
ChatCallable = Callable[[Any, str, list[dict[str, str]]], str]

_TIMEOUT_ENV = "LONG_CONTEXT_TIMEOUT_SECONDS"
_MAX_OUTPUT_ENV = "LONG_CONTEXT_MAX_OUTPUT_TOKENS"

#: Default timeout in seconds when neither an argument nor the env var is set.
_DEFAULT_TIMEOUT_SECONDS = 600.0


def _env_float(name: str) -> float | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _env_int(name: str) -> int | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


class LongContextError(RuntimeError):
    """Raised when the model returns no usable content."""


@dataclass(frozen=True)
class LongContextResponse:
    """One completed long-context call with its routing provenance."""

    content: str
    model: str
    route_tier: RouteTier
    estimated_tokens: int


@dataclass(frozen=True)
class PreparedPrompt:
    """A prompt materialized on disk so it can be inspected before sending."""

    prompt_path: Path
    estimated_tokens: int
    binder_path: Path | None = None
    manifest_path: Path | None = None

    @property
    def prompt(self) -> str:
        return self.prompt_path.read_text(encoding="utf-8")


def prepare_prompt(
    prompt: str,
    *,
    directory: str | Path,
    stem: str = "request",
) -> PreparedPrompt:
    """Write ``prompt`` to ``<directory>/<stem>.prompt.txt`` and return it."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    prompt_path = target / f"{stem}.prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    return PreparedPrompt(prompt_path=prompt_path, estimated_tokens=estimate_tokens(prompt))


def prepare_binder_prompt(
    binder: DrawBinder,
    instruction: str,
    *,
    directory: str | Path,
    stem: str = "draw",
) -> PreparedPrompt:
    """Materialize the exact binder XML, prompt and manifest for later sending.

    The manifest records routing metadata only - never credentials.
    """
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    binder_xml = render_binder_xml(binder)
    binder_path = target / f"{stem}.binder.xml"
    binder_path.write_text(binder_xml, encoding="utf-8")

    prepared = prepare_prompt(
        f"{instruction.strip()}\n\n{binder_xml}", directory=target, stem=stem
    )
    estimated_tokens = binder.total_token_estimate + estimate_tokens(instruction)
    manifest_path = target / f"{stem}.manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "project_id": binder.project_id,
                "draw_number": binder.draw_number,
                "total_token_estimate": binder.total_token_estimate,
                "route_tier": binder.route_tier,
                "estimated_prompt_tokens": estimated_tokens,
                "instruction": instruction,
                "prompt_file": prepared.prompt_path.name,
                "binder_file": binder_path.name,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return PreparedPrompt(
        prompt_path=prepared.prompt_path,
        estimated_tokens=estimated_tokens,
        binder_path=binder_path,
        manifest_path=manifest_path,
    )


def _make_default_chat(
    max_output_tokens: int | None, temperature: float | None
) -> ChatCallable:
    def chat(client: Any, model: str, messages: list[dict[str, str]]) -> str:
        request: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if temperature is not None:
            request["temperature"] = temperature
        if max_output_tokens is not None:
            request["max_tokens"] = max_output_tokens
        response = client.chat.completions.create(**request)
        return response.choices[0].message.content or ""

    return chat


class LongContextClient:
    """Routes a prompt to the standard or long-context endpoint and returns text."""

    def __init__(
        self,
        *,
        token_threshold: int = 100_000,
        chat: ChatCallable | None = None,
        timeout_seconds: float | None = None,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
    ) -> None:
        if token_threshold <= 0:
            raise ValueError("token_threshold must be positive")
        self._token_threshold = token_threshold
        timeout = timeout_seconds if timeout_seconds is not None else _env_float(_TIMEOUT_ENV)
        if timeout is None:
            timeout = _DEFAULT_TIMEOUT_SECONDS
        if timeout <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._timeout_seconds: float = timeout
        resolved_max = (
            max_output_tokens if max_output_tokens is not None else _env_int(_MAX_OUTPUT_ENV)
        )
        if resolved_max is not None and resolved_max <= 0:
            raise ValueError("max_output_tokens must be positive")
        self._max_output_tokens: int | None = resolved_max
        self._temperature = temperature
        self._chat = chat or _make_default_chat(self._max_output_tokens, temperature)

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def max_output_tokens(self) -> int | None:
        return self._max_output_tokens

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        estimated_tokens: int | None = None,
    ) -> LongContextResponse:
        """Complete ``prompt`` on the tier implied by its token estimate."""
        if not prompt.strip():
            raise ValueError("prompt must not be blank")
        tokens = estimate_tokens(prompt) if estimated_tokens is None else estimated_tokens
        if tokens < 0:
            raise ValueError("estimated_tokens must be non-negative")

        client, model, route_tier = get_routed_client(tokens, threshold=self._token_threshold)
        client = client.with_options(timeout=self._timeout_seconds)
        messages: list[dict[str, str]] = []
        if system is not None:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        content = self._chat(client, model, messages)
        if not content or not content.strip():
            raise LongContextError("model returned empty content")
        return LongContextResponse(
            content=content,
            model=model,
            route_tier=route_tier,
            estimated_tokens=tokens,
        )

    def complete_prepared(self, prepared: PreparedPrompt) -> LongContextResponse:
        """Send a prompt that was previously materialized on disk."""
        return self.complete(
            prepared.prompt, estimated_tokens=prepared.estimated_tokens
        )

    def audit_binder(self, binder: DrawBinder, instruction: str) -> LongContextResponse:
        """Render ``binder`` as XML and send it with an audit instruction."""
        prompt = f"{instruction.strip()}\n\n{render_binder_xml(binder)}"
        return self.complete(
            prompt,
            system="You audit construction draw packages. Cite document ids for every finding.",
            estimated_tokens=binder.total_token_estimate + estimate_tokens(instruction),
        )
