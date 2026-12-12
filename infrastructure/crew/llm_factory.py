"""LLM factory routing CrewAI models through AgentRouter."""
from __future__ import annotations

from infrastructure.settings import Settings


def create_llm(settings: Settings):
    from crewai import LLM

    if settings.agentrouter_model.startswith("claude"):
        return LLM(
            model=settings.agentrouter_model,
            provider="anthropic",
            api_key=settings.agentrouter_api_key,
            base_url=settings.agentrouter_base_url,
            client_params={"default_headers": settings.agentrouter_headers},
            max_tokens=4096,
        )

    openai_base_url = settings.agentrouter_base_url.rstrip("/")
    if not openai_base_url.endswith("/v1"):
        openai_base_url += "/v1"

    return LLM(
        model=settings.agentrouter_model,
        provider="openai",
        api="responses",
        api_key=settings.agentrouter_api_key,
        base_url=openai_base_url,
        default_headers=settings.agentrouter_headers,
    )
