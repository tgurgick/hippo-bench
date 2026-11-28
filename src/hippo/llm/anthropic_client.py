"""Anthropic Messages API client. The key comes from the environment only."""

from __future__ import annotations

from typing import Any

import anthropic

from hippo.llm.base import LLMResponse, ToolCall, Usage, cost_usd


class AnthropicLLM:
    def __init__(self) -> None:
        self._client = anthropic.Anthropic()

    def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16000,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools
        resp = self._client.messages.create(**kwargs)
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [
            ToolCall(id=b.id, name=b.name, input=dict(b.input))
            for b in resp.content
            if b.type == "tool_use"
        ]
        usage = Usage(
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            cost_usd=cost_usd(
                "anthropic", model, resp.usage.input_tokens, resp.usage.output_tokens
            ),
        )
        # resp.content goes back into the conversation as-is so thinking blocks survive.
        return LLMResponse(
            text=text,
            tool_calls=calls,
            usage=usage,
            stop_reason=resp.stop_reason or "",
            raw_content=list(resp.content),
        )
