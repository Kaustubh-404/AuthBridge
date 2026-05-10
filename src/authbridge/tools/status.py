"""Tool 6: check_pa_status.

Polls the payer for the PA decision. In production this hits the payer's
PAS $inquire endpoint and returns a structured ClaimResponse. In demo mode
we hand the submitted policy + evidence to the shadow_payer module — Claude
reasons over the actual case and renders a defensible verdict (approved,
denied, info-requested, or partially-approved). The optional --force-denial
demo flag makes the shadow payer harsher so the appeal path is exercised.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

from ..audit import audit_log
from ..fhir_client import FhirClient
from ..sharp_context import current_sharp_context
from ..submission_store import get as _store_get, update_decision as _store_update

logger = logging.getLogger(__name__)


CHECK_PA_STATUS_SCHEMA = {
    "name": "check_pa_status",
    "description": (
        "Check the status of a previously submitted prior-authorization "
        "request. Returns one of 'pending', 'approved', 'denied', "
        "'partially-approved', or 'info-requested', along with the payer's "
        "rationale and any reference number."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "submission_id": {
                "type": "string",
                "description": "The submission_id returned by tool 5.",
            },
            "tracking_resource": {
                "type": "string",
                "description": "Optional FHIR ref returned by tool 5 (e.g. 'Task/abc').",
            },
        },
        "required": ["submission_id"],
        "additionalProperties": False,
    },
}


async def check_pa_status(
    *,
    submission_id: str,
    tracking_resource: str | None = None,
) -> dict[str, Any]:
    ctx = current_sharp_context()
    audit_log(
        "tool.check_pa_status",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        submission_id=submission_id,
    )

    demo_mode = os.environ.get("DEMO_MODE", "true").lower() in {"1", "true", "yes"}
    if demo_mode:
        record = _store_get(submission_id)
        if record is None:
            # Submission wasn't through us — return a polite pending.
            return {
                "submission_id": submission_id,
                "status": "pending",
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "note": "No record in submission store. Was submit_pa_request called first?",
                "demo_mode": True,
            }
        from ..shadow_payer import render_decision

        decision = await render_decision(record)
        decision["tracking_resource"] = tracking_resource
        _store_update(submission_id, decision)
        return decision

    # Real-world: poll the payer's PAS $inquire operation.
    async with FhirClient() as fhir:
        if tracking_resource and "/" in tracking_resource:
            rtype, rid = tracking_resource.split("/", 1)
            try:
                resource = await fhir.read(rtype, rid)
                return _parse_payer_response(resource, submission_id)
            except Exception as e:
                logger.warning("status read failed for %s: %s", tracking_resource, e)
        return {
            "submission_id": submission_id,
            "status": "pending",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "note": "No payer response yet.",
        }


def _parse_payer_response(
    resource: dict[str, Any], submission_id: str
) -> dict[str, Any]:
    """Translate a payer ClaimResponse or Task into AuthBridge's status shape."""
    rtype = resource.get("resourceType")
    if rtype == "Task":
        biz = (resource.get("businessStatus") or {}).get("text") or resource.get("status")
        return {
            "submission_id": submission_id,
            "status": (biz or "pending").lower(),
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "raw_resource_type": rtype,
        }
    if rtype == "ClaimResponse":
        outcome = (resource.get("outcome") or "").lower()
        status = {
            "complete": "approved",
            "partial": "partially-approved",
            "queued": "pending",
            "error": "denied",
        }.get(outcome, "pending")
        return {
            "submission_id": submission_id,
            "status": status,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "auth_number": resource.get("preAuthRef"),
            "raw_resource_type": rtype,
        }
    return {
        "submission_id": submission_id,
        "status": "pending",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "raw_resource_type": rtype,
    }
