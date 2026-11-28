"""Shared LLM types, pricing and the provider factory.

Messages use the Anthropic Messages shape (role + content blocks) throughout; other
providers translate at their own edge.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

# USD per million tokens (input, output). Anthropic first-party rates as of 2026-11-03.
# A model missing from this table cannot be used for paid calls: add its price first.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd


class BudgetExceeded(RuntimeError):
    """A stage reached its spend cap and stopped before the next paid call.

    Every budgeted stage raises this one class, so a handler catches it whichever stage
    stopped. ``usage`` is what the stage had spent, when the stage that raised knows it.
    """

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    stop_reason: str
    # Content blocks to append to the conversation unchanged (keeps thinking blocks intact).
    raw_content: list[Any] = field(default_factory=list)


class LLMClient(Protocol):
    def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16000,
    ) -> LLMResponse: ...


def is_free(provider: str) -> bool:
    return provider == "mock"


def price_for(provider: str, model: str) -> tuple[float, float]:
    if is_free(provider):
        return (0.0, 0.0)
    if model not in PRICES:
        raise KeyError(
            f"no price on file for {model!r}; add it to hippo.llm.base.PRICES before spending"
        )
    return PRICES[model]


def cost_usd(provider: str, model: str, input_tokens: int, output_tokens: int) -> float:
    p_in, p_out = price_for(provider, model)
    return (input_tokens * p_in + output_tokens * p_out) / 1_000_000


def get_client(provider: str) -> LLMClient:
    if provider == "mock":
        from hippo.llm.mock import MockLLM

        return MockLLM()
    if provider == "anthropic":
        from hippo.llm.anthropic_client import AnthropicLLM

        return AnthropicLLM()
    if provider == "openai":
        from hippo.llm.openai_client import OpenAILLM

        return OpenAILLM()
    raise ValueError(f"unknown provider {provider!r}")
