"""OpenAI client, text-only. Used for judges from M3; tool use is not implemented."""

from __future__ import annotations

from typing import Any

import openai

from hippo.llm.base import LLMResponse, Usage, cost_usd


class OpenAILLM:
    def __init__(self) -> None:
        self._client = openai.OpenAI()

    def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 16000,
    ) -> LLMResponse:
        if tools:
            raise NotImplementedError("the OpenAI client does not support tools yet")
        chat = [{"role": "system", "content": system}]
        for m in messages:
            if not isinstance(m["content"], str):
                raise NotImplementedError("the OpenAI client accepts plain-text messages only")
            chat.append({"role": m["role"], "content": m["content"]})
        resp = self._client.chat.completions.create(
            model=model, messages=chat, max_completion_tokens=max_tokens
        )
        text = resp.choices[0].message.content or ""
        tokens_in = resp.usage.prompt_tokens if resp.usage else 0
        tokens_out = resp.usage.completion_tokens if resp.usage else 0
        usage = Usage(tokens_in, tokens_out, cost_usd("openai", model, tokens_in, tokens_out))
        return LLMResponse(
            text=text,
            tool_calls=[],
            usage=usage,
            stop_reason=resp.choices[0].finish_reason or "",
            raw_content=[{"type": "text", "text": text}],
        )
