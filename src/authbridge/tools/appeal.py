"""Tool 7: generate_appeal_letter.

When tool 6 returns 'denied', this tool drafts the appeal letter. Per AMA
2024 data, 81.7% of appealed PA denials are overturned — meaning the
denial system is rejecting medically necessary care at scale, and an
auto-appeal pipeline has enormous patient-impact leverage.

The appeal letter is structurally distinct from the initial justification:
it must (a) directly address the payer's stated denial rationale,
(b) cite the specific evidence the payer claimed was missing, and
(c) reference the payer's own published policy by URL where possible.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ..audit import audit_log
from ..claude_client import CacheableBlock, ClaudeClient
from ..sharp_context import current_sharp_context

logger = logging.getLogger(__name__)


GENERATE_APPEAL_LETTER_SCHEMA = {
    "name": "generate_appeal_letter",
    "description": (
        "Draft a formal appeal letter for a denied prior-authorization request. "
        "Directly addresses the payer's denial rationale, cites the patient "
        "evidence the payer overlooked, and references applicable clinical "
        "guidelines. Returns letter text plus citation map."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "service_display": {"type": "string"},
            "denial_rationale": {
                "type": "string",
                "description": "The payer's stated reason for denial (from tool 6).",
            },
            "denial_reason_codes": {
                "type": "array",
                "items": {"type": "string"},
                "default": [],
            },
            "original_justification": {
                "type": "string",
                "description": "The letter from the initial PA submission.",
            },
            "evidence_packet": {
                "type": "object",
                "description": "Evidence packet (from tool 3) — possibly enriched since denial.",
            },
            "payer_policy_summary": {
                "type": "string",
                "description": "The payer's written coverage policy.",
            },
            "patient_summary": {
                "type": "object",
            },
            "guideline_excerpt": {
                "type": "string",
                "default": "",
            },
        },
        "required": [
            "service_display",
            "denial_rationale",
            "original_justification",
            "evidence_packet",
            "payer_policy_summary",
            "patient_summary",
        ],
        "additionalProperties": False,
    },
}


SYSTEM_PROMPT = """You are drafting an appeal letter for a denied prior-authorization
request. The first submission was denied; the patient may suffer if this
appeal also fails. You write with that stake in mind — but the letter still
must be factual, grounded only in supplied evidence, and professional.

Hard rules:

1. Open by stating the appeal is for the named service and reference the
   payer's denial reason directly. Do not be deferential — be precise.

2. Address each denial reason in its own paragraph. For each, cite the
   specific evidence in the packet that contradicts the denial reason.
   Use the field paths from the evidence packet as citations.

3. If a denial reason is "step therapy not met" but the evidence shows
   prior trial of those step-therapy drugs (in `step_therapy_history` or
   `failed_or_discontinued_therapies`), call that out explicitly with
   medication name, dates, and outcome.

4. If a denial reason is "lack of documentation" but the documentation
   exists in the packet, name the FHIR resource type and ID that supplies it.

5. Cite the payer's own policy by quoting the criterion the patient meets.

6. Cite the relevant clinical guideline (NCCN, ADA, ACC/AHA, etc.) when
   supplied, naming the guideline and version.

7. Close with a request for peer-to-peer review if the appeal is denied,
   and state the appeal deadline.

Output a single JSON object:
  - letter: the appeal letter body (string, ~400-600 words)
  - rebuttals: array of {"denial_point": str, "rebuttal": str, "evidence": str}
  - cited_guidelines: array of strings
  - escalation_recommendation: one of "peer-to-peer", "external-review",
    "state-insurance-board", or "accept-denial"
  - estimated_overturn_probability: number 0-1
"""


async def generate_appeal_letter(
    *,
    service_display: str,
    denial_rationale: str,
    original_justification: str,
    evidence_packet: dict[str, Any],
    payer_policy_summary: str,
    patient_summary: dict[str, Any],
    denial_reason_codes: list[str] | None = None,
    guideline_excerpt: str = "",
) -> dict[str, Any]:
    ctx = current_sharp_context()
    audit_log(
        "tool.generate_appeal_letter",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        service=service_display,
    )

    denial_reason_codes = denial_reason_codes or []

    system_blocks = [CacheableBlock(text=SYSTEM_PROMPT, cache=True, ttl="1h")]
    if guideline_excerpt:
        system_blocks.append(
            CacheableBlock(
                text=f"<clinical_guideline>\n{guideline_excerpt}\n</clinical_guideline>",
                cache=True,
                ttl="1h",
            )
        )

    user_blocks = [
        CacheableBlock(
            text=f"<payer_policy>\n{payer_policy_summary}\n</payer_policy>",
            cache=True,
            ttl="1h",
        ),
        CacheableBlock(
            text=(
                "<denial>\n"
                f"Reason: {denial_rationale}\n"
                f"Codes: {', '.join(denial_reason_codes) or 'none'}\n"
                "</denial>\n"
                "<original_justification>\n"
                f"{original_justification}\n"
                "</original_justification>\n"
                "<patient>\n"
                f"Service: {service_display}\n"
                f"Gender: {patient_summary.get('gender', '?')}\n"
                f"DOB: {patient_summary.get('birth_date', '?')}\n"
                "</patient>\n"
                "<evidence_packet>\n"
                + json.dumps(evidence_packet, indent=2, default=str)
                + "\n</evidence_packet>\n\n"
                "Generate the JSON described in the system prompt. Return ONLY the JSON object."
            ),
            cache=False,
        ),
    ]

    client = ClaudeClient()
    result = await client.generate(
        system_blocks=system_blocks,
        user_blocks=user_blocks,
        max_tokens=2500,
    )

    parsed = _parse_json(result.text)
    parsed.setdefault("rebuttals", [])
    parsed.setdefault("cited_guidelines", [])
    parsed.setdefault("escalation_recommendation", "peer-to-peer")
    parsed.setdefault("estimated_overturn_probability", 0.82)
    parsed["_telemetry"] = {
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cache_read_tokens": result.cache_read_input_tokens,
        "cache_hit_ratio": round(result.cache_hit_ratio, 3),
        "model": client.model,
    }
    return parsed


def _parse_json(text: str) -> dict[str, Any]:
    s = text.strip()
    if s.startswith("```"):
        s = s.split("```", 2)[1]
        if s.startswith("json"):
            s = s[4:]
        s = s.rsplit("```", 1)[0]
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1:
        return {"letter": text, "_parse_error": "no JSON object found"}
    try:
        return json.loads(s[start : end + 1])
    except json.JSONDecodeError as e:
        return {"letter": text, "_parse_error": str(e)}
