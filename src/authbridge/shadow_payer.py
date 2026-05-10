"""Shadow payer — Claude-based reasoned decision simulator.

In production, `check_pa_status` polls the payer's Da Vinci PAS endpoint
for a real decision. For the demo, we cannot call a live payer. The naive
fallback is a coin flip; the right fallback is an LLM that actually reads
the policy and the submitted evidence and renders a defensible verdict.

This module gives `check_pa_status` a *reasoning* stand-in. It produces
the same shape of decision (`approved` / `denied` / `partially-approved` /
`info-requested`) but the verdict is derived from the case, not from a
hash of the submission ID. That makes the demo honest: when the FHIR
record is strong, the agent gets approved; when evidence is missing, it
gets denied for the right reason.

The shadow payer reads its inputs from the submission_store (populated by
`submit_pa_request`) — it does not have access to PHI beyond what was in
the submitted bundle.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from .audit import audit_log
from .claude_client import CacheableBlock, ClaudeClient
from .sharp_context import current_sharp_context
from .submission_store import SubmissionRecord

logger = logging.getLogger(__name__)


SHADOW_PAYER_SYSTEM = """You are a medical-policy reviewer working for a US health
insurance payer. You read prior-authorization submissions and render a
decision: approved, denied, partially-approved, or info-requested.

You are strict, fair, and explicit. You apply the payer's coverage policy
exactly as written — you do not invent additional requirements, and you do
not waive published requirements out of compassion.

How you decide:

  - APPROVED: every required policy criterion is supported by an item in
    the evidence packet. The justification letter cites those items.

  - PARTIALLY-APPROVED: the criteria are met but the requested quantity or
    duration exceeds policy. Approve a reduced/time-limited course.

  - INFO-REQUESTED: one or two criteria lack supporting evidence in the
    packet (not absent in the patient — absent in what was submitted),
    AND the missing evidence is the kind a clinician could supply within
    14 days. Name what you need.

  - DENIED: a hard policy criterion is unmet (wrong indication, failed
    step-therapy not documented, contraindication, off-label use without
    coverage). Cite the specific criterion that failed.

You never produce a verdict that the policy text and the evidence packet
do not jointly support. If the evidence packet is empty or trivial, that
is itself grounds for INFO-REQUESTED.

Output a single JSON object:
{
  "status": "approved" | "denied" | "partially-approved" | "info-requested",
  "decision_rationale": "<2-4 sentence explanation>",
  "criteria_evaluation": [
    {"criterion": "<verbatim from policy>",
     "met": true|false,
     "evidence_cited": "<which packet item supports it, or 'missing'>"}
  ],
  "info_needed": ["<list of items the payer would request, only if status is info-requested>"],
  "denial_reason_codes": ["<short codes, only if denied>"],
  "approved_quantity_modifier": "<optional, only if partially-approved>",
  "valid_through_days": <number, only if approved or partially-approved>
}
"""


async def render_decision(record: SubmissionRecord) -> dict[str, Any]:
    """Run Claude as a payer reviewer over the submitted PA record."""

    ctx = current_sharp_context()
    audit_log(
        "shadow_payer.render_decision",
        trace_id=ctx.trace_id,
        submission_id=record.submission_id,
    )

    if not os.environ.get("ANTHROPIC_API_KEY"):
        return _heuristic_decision(record)

    client = ClaudeClient()

    system_blocks = [CacheableBlock(text=SHADOW_PAYER_SYSTEM, cache=True, ttl="1h")]

    user_blocks = [
        CacheableBlock(
            text=(
                "<payer_policy>\n"
                f"{record.payer_policy_summary}\n"
                "</payer_policy>"
            ),
            cache=True,
            ttl="1h",
        ),
        CacheableBlock(
            text=(
                "<request>\n"
                f"Service: {record.service_display}\n"
                f"Service code: {record.service_code}\n"
                f"Indication ICD-10: {', '.join(record.indication_icd10) or 'unspecified'}\n"
                f"Payer: {record.payer_id}\n"
                f"Submission: {record.submission_id}\n"
                "</request>\n\n"
                "<submitted_justification>\n"
                f"{record.justification_letter}\n"
                "</submitted_justification>\n\n"
                "<evidence_packet>\n"
                f"{json.dumps(record.evidence_packet, indent=2, default=str)}\n"
                "</evidence_packet>\n\n"
                "Render your decision. Return ONLY the JSON object described in the system prompt."
            ),
            cache=False,
        ),
    ]

    try:
        result = await client.generate(
            system_blocks=system_blocks,
            user_blocks=user_blocks,
            max_tokens=1500,
        )
    except Exception as e:
        logger.warning("shadow payer LLM call failed: %s — falling back to heuristic", e)
        return _heuristic_decision(record)

    parsed = _parse_json(result.text)
    if "status" not in parsed:
        return _heuristic_decision(record)

    decision = _format_decision(record, parsed)
    decision["_telemetry"] = {
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cache_read_tokens": result.cache_read_input_tokens,
        "cache_hit_ratio": round(result.cache_hit_ratio, 3),
        "model": client.model,
    }
    return decision


# ----------------------------------------------------------- output shaping


def _format_decision(record: SubmissionRecord, parsed: dict[str, Any]) -> dict[str, Any]:
    status = parsed.get("status", "pending")
    short = record.submission_id.upper()[:8]
    base: dict[str, Any] = {
        "submission_id": record.submission_id,
        "status": status,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "decision_rationale": parsed.get("decision_rationale", ""),
        "criteria_evaluation": parsed.get("criteria_evaluation", []),
        "demo_mode": True,
        "decision_source": "shadow_payer:claude",
    }
    if status == "approved":
        base["payer_reference"] = f"AUTH-{short}"
        base["auth_number"] = base["payer_reference"]
        base["valid_from"] = datetime.now(timezone.utc).date().isoformat()
        base["valid_through_days"] = parsed.get("valid_through_days", 90)
        base["next_action"] = "notify_physician_approved"
    elif status == "partially-approved":
        base["payer_reference"] = f"AUTH-{short}"
        base["approved_quantity_modifier"] = parsed.get(
            "approved_quantity_modifier", "30-day trial"
        )
        base["valid_through_days"] = parsed.get("valid_through_days", 30)
        base["next_action"] = "notify_physician_partial"
    elif status == "info-requested":
        base["payer_reference"] = f"INQ-{short}"
        base["info_needed"] = parsed.get("info_needed", [])
        base["next_action"] = "gather_clinical_evidence_then_resubmit"
    elif status == "denied":
        base["payer_reference"] = f"DEN-{short}"
        base["denial_reason_codes"] = parsed.get("denial_reason_codes", [])
        base["appeal_deadline_days"] = 60
        base["appeal_success_rate_estimate"] = 0.82
        base["next_action"] = "generate_appeal_letter"
    return base


# ------------------------------------------------------- fallback heuristic


def _heuristic_decision(record: SubmissionRecord) -> dict[str, Any]:
    """Deterministic but evidence-aware fallback when no API key is set."""
    completeness = (
        record.evidence_packet.get("evidence_completeness", {}).get("score_4", 0)
    )
    has_indication = bool(record.evidence_packet.get("indication_evidence"))
    has_step = bool(record.evidence_packet.get("step_therapy_history"))
    has_labs = bool(record.evidence_packet.get("relevant_labs"))

    short = record.submission_id.upper()[:8]
    base = {
        "submission_id": record.submission_id,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "demo_mode": True,
        "decision_source": "shadow_payer:heuristic",
        "criteria_evaluation": [],
    }

    if completeness >= 3 and has_indication and (has_labs or has_step):
        base.update(
            {
                "status": "approved",
                "decision_rationale": (
                    "Coverage criteria met based on the submitted evidence packet "
                    f"(completeness {completeness}/4)."
                ),
                "payer_reference": f"AUTH-{short}",
                "auth_number": f"AUTH-{short}",
                "valid_through_days": 90,
                "next_action": "notify_physician_approved",
            }
        )
    elif not has_indication:
        base.update(
            {
                "status": "denied",
                "decision_rationale": (
                    "Indication not substantiated by the submitted evidence packet — "
                    "no Condition resource matches the supplied ICD-10."
                ),
                "payer_reference": f"DEN-{short}",
                "denial_reason_codes": ["D-101"],
                "appeal_deadline_days": 60,
                "appeal_success_rate_estimate": 0.82,
                "next_action": "generate_appeal_letter",
            }
        )
    else:
        base.update(
            {
                "status": "info-requested",
                "decision_rationale": (
                    "One or more required evidence items are missing from the submission."
                ),
                "payer_reference": f"INQ-{short}",
                "info_needed": ["Most recent supporting labs/imaging", "Provider attestation"],
                "next_action": "gather_clinical_evidence_then_resubmit",
            }
        )
    return base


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
        return {}
    try:
        return json.loads(s[start : end + 1])
    except json.JSONDecodeError as e:
        logger.warning("shadow payer JSON parse failed: %s", e)
        return {}
