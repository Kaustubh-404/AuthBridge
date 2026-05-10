"""Anthropic API wrapper with prompt caching for AuthBridge.

Used by tools 4 (`generate_pa_justification`) and 7 (`generate_appeal_letter`).
The wrapper is async-friendly (uses anthropic.AsyncAnthropic) and applies a
4-block prompt cache layout:

  Block 1: system instructions (cached, ~1 day)
  Block 2: payer policy text (cached per payer+procedure, ~1 hour)
  Block 3: clinical guideline excerpts (cached per condition, ~1 hour)
  Block 4: patient-specific evidence (not cached — varies per request)

This drives down per-request cost when AuthBridge is processing many PAs
against the same payer and condition (the common pattern in a hospital).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

import anthropic

logger = logging.getLogger(__name__)

DEFAULT_MODEL = os.environ.get("AUTHBRIDGE_MODEL", "claude-opus-4-7")
DEFAULT_FAST_MODEL = os.environ.get("AUTHBRIDGE_FAST_MODEL", "claude-haiku-4-5-20251001")
MAX_OUTPUT_TOKENS = 4096


@dataclass
class CacheableBlock:
    """A text block that can be marked for prompt caching."""

    text: str
    cache: bool = False
    ttl: str = "5m"  # Anthropic supports "5m" (default) and "1h"

    def to_block(self) -> dict[str, Any]:
        block: dict[str, Any] = {"type": "text", "text": self.text}
        if self.cache:
            cc: dict[str, Any] = {"type": "ephemeral"}
            if self.ttl == "1h":
                cc["ttl"] = "1h"
            block["cache_control"] = cc
        return block


class ClaudeClient:
    """Thin async wrapper around anthropic.AsyncAnthropic with cache hooks."""

    def __init__(self, *, api_key: str | None = None, model: str | None = None):
        self.model = model or DEFAULT_MODEL
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"),
        )

    async def generate(
        self,
        *,
        system_blocks: list[CacheableBlock],
        user_blocks: list[CacheableBlock],
        max_tokens: int = MAX_OUTPUT_TOKENS,
        model: str | None = None,
        temperature: float | None = None,
    ) -> "ClaudeResult":
        """Run a single non-streaming completion.

        Returns the raw text plus cache-usage metrics so callers can surface
        cost-savings telemetry in the audit log.

        Note: claude-opus-4-7 and later models deprecate the temperature
        parameter; we omit it unless an explicit value is supplied.
        """
        kwargs: dict[str, Any] = {
            "model": model or self.model,
            "max_tokens": max_tokens,
            "system": [b.to_block() for b in system_blocks],
            "messages": [
                {
                    "role": "user",
                    "content": [b.to_block() for b in user_blocks],
                }
            ],
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        msg = await self._client.messages.create(**kwargs)
        text = "".join(
            block.text for block in msg.content if getattr(block, "type", None) == "text"
        )
        usage = msg.usage
        return ClaudeResult(
            text=text,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            stop_reason=msg.stop_reason or "end_turn",
        )


@dataclass
class ClaudeResult:
    text: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    stop_reason: str

    @property
    def cache_hit_ratio(self) -> float:
        total_in = self.input_tokens + self.cache_read_input_tokens
        if total_in == 0:
            return 0.0
        return self.cache_read_input_tokens / total_in
