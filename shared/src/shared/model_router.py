import os
from dataclasses import dataclass
from typing import Literal

from dotenv import load_dotenv
from openai import OpenAI

# Load .env once at import so LONG_CONTEXT_* / LLM_* settings apply everywhere
# the router is used. Real environment variables still take precedence.
load_dotenv()

RouteTier = Literal["STANDARD", "LONG_CONTEXT"]

@dataclass(frozen=True)
class ModelEndpointConfig:
    base_url: str
    api_key: str
    model: str

def route_tier(estimated_tokens: int, threshold: int = 100_000) -> RouteTier:
    """Deterministic routing decision: >= threshold goes long-context."""
    return "LONG_CONTEXT" if estimated_tokens >= threshold else "STANDARD"

def routed_model(tier: RouteTier) -> str:
    """Configured model name for a tier (display only, no client is built)."""
    if tier == "LONG_CONTEXT":
        return os.getenv("LONG_CONTEXT_MODEL", "subq-savant")
    return os.getenv("STANDARD_MODEL", "gpt-4o-mini")

def get_routed_client(estimated_tokens: int, threshold: int = 100_000) -> tuple[OpenAI, str, RouteTier]:
    """
    Routes workloads < threshold to STANDARD_MODEL and >= threshold to LONG_CONTEXT_MODEL.
    """
    if route_tier(estimated_tokens, threshold) == "LONG_CONTEXT":
        cfg = ModelEndpointConfig(
            base_url=os.getenv("LONG_CONTEXT_BASE_URL", "https://subq.ai"),
            api_key=os.getenv("LONG_CONTEXT_API_KEY", "placeholder"),
            model=os.getenv("LONG_CONTEXT_MODEL", "subq-savant"),
        )
        return OpenAI(base_url=cfg.base_url, api_key=cfg.api_key), cfg.model, "LONG_CONTEXT"

    cfg = ModelEndpointConfig(
        base_url=os.getenv("LLM_BASE_URL", "https://openai.com"),
        api_key=os.getenv("LLM_API_KEY", "placeholder"),
        model=os.getenv("STANDARD_MODEL", "gpt-4o-mini"),
    )
    return OpenAI(base_url=cfg.base_url, api_key=cfg.api_key), cfg.model, "STANDARD"
