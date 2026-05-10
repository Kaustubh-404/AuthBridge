"""AuthBridge agent loop — Claude as the orchestrator.

This is the heart of the agent. Given a clinician's order and a SHARP
context, Claude — not a hardcoded sequence — decides which of the seven
tools to call, in what order, with what arguments, until it has either
produced an approval, a denial with appeal, or an info-request response.

The loop uses the Anthropic Messages API with `tools` (function-calling).
Each iteration:

  1. Send the conversation so far to Claude with the full tool catalog.
  2. If Claude returns one or more `tool_use` blocks, run those tools
     concurrently against the SHARP-bound MCP tool implementations.
  3. Append the assistant turn AND the `tool_result` blocks to the
     conversation, then loop.
  4. If Claude returns only text (`stop_reason="end_turn"`), the agent is
     done — that text is the final answer to the clinician.

Cost discipline: the system prompt and the tool catalog are cached
(`cache_control={"type":"ephemeral","ttl":"1h"}` on the last system block
and the last tool). For a hospital running many PAs against the same
agent definition, this drives the marginal-cost-per-PA into the cents.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import anthropic

from .audit import audit_log
from .sharp_context import current_sharp_context
from .tools import TOOL_REGISTRY

logger = logging.getLogger(__name__)


DEFAULT_MODEL = os.environ.get("AUTHBRIDGE_MODEL", "claude-opus-4-7")
DEFAULT_MAX_ITERATIONS = int(os.environ.get("AUTHBRIDGE_MAX_ITERATIONS", "12"))
DEFAULT_MAX_TOKENS = 4096


SYSTEM_PROMPT = """You are AuthBridge, an autonomous prior-authorization agent.

You have just been launched from an EHR for a patient whose context is
already bound to your tools (you NEVER pass `patient_id` — every tool
already knows). The clinician supplies the order they intend to place,
and your job is to either:

  (a) approve it on the patient's behalf with a signed PA letter,
  (b) on denial, draft an appeal that addresses every denial reason, or
  (c) report an info-request from the payer with the missing items named.

You have seven tools. Use them in the order that makes sense for the case.
A reasonable default trajectory is:

  1. get_patient_pa_context
  2. check_coverage_requirements
       -> if no PA needed, stop and report 'no PA required'
  3. gather_clinical_evidence
       -> if completeness is poor, surface the gap to the clinician
  4. generate_pa_justification
       -> if confidence is "low", route to human; do NOT auto-submit
  5. submit_pa_request
       -> ALWAYS pass `payer_policy_summary` and `evidence_packet` to it
          so the payer side can render a reasoned decision.
  6. check_pa_status
       -> if 'denied', go to step 7
       -> if 'info-requested', call gather_clinical_evidence + submit again
       -> if 'approved' or 'partially-approved', stop with a final summary
  7. generate_appeal_letter (only on denial)

You may call multiple tools in parallel when they are independent.

Hard rules:

* NEVER fabricate clinical facts. Every claim in your output must be
  grounded in a tool result.
* NEVER include patient name, MRN, DOB, address, phone, or email in your
  conversational output. Refer to "the patient".
* When you reach a terminal state, finish with a concise plain-text
  summary aimed at a busy clinician: result, reasoning, next action.
  Three or four short sentences max. No headers, no preamble.
* If a tool returns an error, do NOT retry blindly — read the error and
  decide whether to recover or escalate.
"""


# ----------------------------------------------------------- tool catalog


def _to_anthropic_tool(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert an MCP tool schema into Anthropic's tool-use shape."""
    return {
        "name": schema["name"],
        "description": schema["description"],
        "input_schema": schema["inputSchema"],
    }


def _build_tool_catalog() -> list[dict[str, Any]]:
    catalog = [_to_anthropic_tool(schema) for _, schema in TOOL_REGISTRY.values()]
    # Cache the catalog so we pay the prompt-cache write once per hour and
    # read on every subsequent PA the platform processes.
    if catalog:
        catalog[-1]["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
    return catalog


# ---------------------------------------------------------- loop dataclass


@dataclass
class AgentTrace:
    """Full trace of an agent loop — for auditing and demo display."""

    iterations: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    final_text: str = ""
    final_decision: dict[str, Any] | None = None
    elapsed_s: float = 0.0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    stop_reason: str = ""

    def total_tokens(self) -> int:
        return self.total_input_tokens + self.total_output_tokens


# ------------------------------------------------------------- progress hook


ProgressCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]


async def _emit(cb: ProgressCallback | None, event: str, payload: dict[str, Any]) -> None:
    if cb is None:
        return
    res = cb(event, payload)
    if asyncio.iscoroutine(res):
        await res


# ---------------------------------------------------------- the loop itself


async def run_agent(
    *,
    order_description: str,
    model: str | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    progress: ProgressCallback | None = None,
) -> AgentTrace:
    """Run the AuthBridge agent loop for one order against the bound SHARP context.

    Returns an AgentTrace with the full conversation history, tool calls,
    final text, and token telemetry.
    """
    ctx = current_sharp_context()
    audit_log(
        "agent_loop.start",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        user=ctx.user.id if ctx.user else None,
    )

    client = anthropic.AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    system_blocks = [
        {
            "type": "text",
            "text": SYSTEM_PROMPT,
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        }
    ]

    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"<order>\n{order_description}\n</order>\n\n"
                        "Run the prior-authorization workflow for this order. "
                        "Begin with whatever tool you need; finish with the final "
                        "concise summary for the clinician."
                    ),
                }
            ],
        }
    ]

    tools = _build_tool_catalog()
    trace = AgentTrace()
    started = time.perf_counter()

    for iteration in range(1, max_iterations + 1):
        trace.iterations = iteration

        await _emit(progress, "model.request", {"iteration": iteration})

        response = await client.messages.create(
            model=model or DEFAULT_MODEL,
            max_tokens=DEFAULT_MAX_TOKENS,
            system=system_blocks,
            tools=tools,
            messages=messages,
        )

        usage = response.usage
        trace.total_input_tokens += usage.input_tokens
        trace.total_output_tokens += usage.output_tokens
        trace.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        trace.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0
        trace.stop_reason = response.stop_reason or ""

        await _emit(
            progress,
            "model.response",
            {
                "iteration": iteration,
                "stop_reason": response.stop_reason,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read": trace.cache_read_tokens,
            },
        )

        # Capture any conversational text from this turn for downstream display.
        turn_text = "".join(
            block.text
            for block in response.content
            if getattr(block, "type", None) == "text"
        )

        # Find tool_use blocks; they're what we have to execute.
        tool_use_blocks = [
            b for b in response.content if getattr(b, "type", None) == "tool_use"
        ]

        # Append the assistant turn to the message history regardless.
        messages.append(
            {
                "role": "assistant",
                "content": [_block_to_dict(b) for b in response.content],
            }
        )

        if not tool_use_blocks:
            # End of agent run.
            trace.final_text = turn_text.strip()
            trace.elapsed_s = time.perf_counter() - started
            await _emit(progress, "agent.final", {"text": trace.final_text})
            audit_log(
                "agent_loop.end",
                trace_id=ctx.trace_id,
                iterations=trace.iterations,
                input_tokens=trace.total_input_tokens,
                output_tokens=trace.total_output_tokens,
                cache_read=trace.cache_read_tokens,
                stop_reason=trace.stop_reason,
            )
            return trace

        # Run all tool calls in this turn concurrently.
        tool_results = await asyncio.gather(
            *[_run_tool_block(b, progress) for b in tool_use_blocks]
        )

        # The locally-captured tool result carries `content_obj` for trace
        # summarization. Anthropic rejects unknown fields, so build a
        # wire-clean copy before appending to the message history.
        wire_results = [_strip_for_wire(r) for r in tool_results]

        # Strip cache_control from every prior tool_result before adding a
        # new breakpoint — Anthropic enforces a max of 4 cache_control
        # blocks per request. We hold one breakpoint each for the system
        # prompt and the tool catalog; only the *latest* tool_result also
        # gets one, so the running total stays at 3.
        _strip_old_cache_breakpoints(messages)
        if wire_results:
            wire_results[-1]["cache_control"] = {"type": "ephemeral"}

        for block, result in zip(tool_use_blocks, tool_results):
            trace.tool_calls.append(
                {
                    "iteration": iteration,
                    "tool": block.name,
                    "input": block.input,
                    "is_error": result.get("is_error", False),
                    "result_summary": _summarize_result(block.name, result.get("content_obj")),
                }
            )

        messages.append({"role": "user", "content": wire_results})

        # If the agent reported a terminal payer decision in the latest
        # tool call, we still let it iterate one more time so it can write
        # the final clinician-facing summary.
        terminal_decision = next(
            (
                tc.get("result_summary", {})
                for tc in trace.tool_calls
                if tc.get("tool") == "check_pa_status"
            ),
            None,
        )
        if terminal_decision:
            trace.final_decision = terminal_decision

    # Hit max iterations without natural stop.
    trace.elapsed_s = time.perf_counter() - started
    trace.final_text = (
        trace.final_text
        or "Agent did not converge within the iteration budget. "
        "See the trace for the partial result."
    )
    audit_log(
        "agent_loop.max_iterations",
        trace_id=ctx.trace_id,
        iterations=trace.iterations,
    )
    return trace


# ---------------------------------------------------------- block helpers


def _strip_for_wire(result: dict[str, Any]) -> dict[str, Any]:
    """Drop locally-tracked fields that Anthropic's tool_result schema rejects."""
    return {k: v for k, v in result.items() if k != "content_obj"}


def _strip_old_cache_breakpoints(messages: list[dict[str, Any]]) -> None:
    """Remove cache_control from prior user-message tool_result blocks in place."""
    for msg in messages:
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                block.pop("cache_control", None)


def _block_to_dict(block: Any) -> dict[str, Any]:
    """Serialize an Anthropic content block to a plain dict for re-sending."""
    btype = getattr(block, "type", None)
    if btype == "text":
        return {"type": "text", "text": block.text}
    if btype == "tool_use":
        return {
            "type": "tool_use",
            "id": block.id,
            "name": block.name,
            "input": block.input,
        }
    if btype == "thinking":
        return {"type": "thinking", "thinking": getattr(block, "thinking", "")}
    return {"type": btype or "unknown"}


async def _run_tool_block(
    block: Any, progress: ProgressCallback | None
) -> dict[str, Any]:
    """Execute one tool_use block and return a tool_result block."""
    name = block.name
    arguments: dict[str, Any] = block.input or {}

    await _emit(progress, "tool.call", {"tool": name, "input": arguments})

    if name not in TOOL_REGISTRY:
        return {
            "type": "tool_result",
            "tool_use_id": block.id,
            "is_error": True,
            "content": json.dumps({"error": f"unknown tool: {name}"}),
        }

    fn, _ = TOOL_REGISTRY[name]
    accepted = set(fn.__code__.co_varnames[: fn.__code__.co_argcount + fn.__code__.co_kwonlyargcount])
    filtered = {k: v for k, v in arguments.items() if k in accepted}

    is_error = False
    try:
        result = await fn(**filtered)
    except Exception as e:
        logger.exception("tool %s failed", name)
        result = {"error": "tool_error", "tool": name, "message": str(e)}
        is_error = True

    text = json.dumps(result, default=str)
    # Anthropic tool_result content cap is generous, but keep payloads
    # bounded so a single chatty FHIR call can't blow the context.
    if len(text) > 30_000:
        text = text[:29_500] + '..."__truncated":true}'

    await _emit(
        progress,
        "tool.result",
        {"tool": name, "is_error": is_error, "bytes": len(text)},
    )

    return {
        "type": "tool_result",
        "tool_use_id": block.id,
        "is_error": is_error,
        "content": text,
        "content_obj": result,
    }


def _summarize_result(tool_name: str, result: Any) -> dict[str, Any]:
    """Pull out the most-useful fields for trace display."""
    if not isinstance(result, dict):
        return {}
    if tool_name == "get_patient_pa_context":
        return {"counts": result.get("counts")}
    if tool_name == "check_coverage_requirements":
        return {
            "pa_required": result.get("pa_required"),
            "payer": result.get("payer"),
            "next_action": result.get("next_action"),
        }
    if tool_name == "gather_clinical_evidence":
        return result.get("evidence_completeness", {})
    if tool_name == "generate_pa_justification":
        return {
            "confidence": result.get("confidence"),
            "approval_probability": result.get("estimated_approval_probability"),
            "letter_chars": len(result.get("letter", "")),
        }
    if tool_name == "submit_pa_request":
        return {
            "submission_id": result.get("submission_id"),
            "status": result.get("status"),
        }
    if tool_name == "check_pa_status":
        return {
            "status": result.get("status"),
            "rationale": result.get("decision_rationale"),
            "payer_reference": result.get("payer_reference"),
            "next_action": result.get("next_action"),
        }
    if tool_name == "generate_appeal_letter":
        return {
            "letter_chars": len(result.get("letter", "")),
            "escalation": result.get("escalation_recommendation"),
        }
    return {"keys": list(result.keys())[:8]}
