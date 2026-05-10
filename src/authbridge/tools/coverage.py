"""Tool 2: check_coverage_requirements.

Given a proposed order (CPT/HCPCS/RxNorm code) and the patient's active
Coverage, determine whether prior authorization is required and which
clinical evidence the payer's policy will demand.

In production this calls the payer's Da Vinci CRD endpoint (a CDS Hooks
service registered for `order-select` / `order-sign`). For the demo we
resolve against the local PolicyStore so the agent can run end-to-end
against the public HAPI test FHIR server.
"""

from __future__ import annotations

import logging
from typing import Any

from ..audit import audit_log
from ..fhir_client import FhirClient
from ..policy_store import get_policy_store
from ..sharp_context import current_sharp_context

logger = logging.getLogger(__name__)


CHECK_COVERAGE_REQUIREMENTS_SCHEMA = {
    "name": "check_coverage_requirements",
    "description": (
        "For a proposed order (CPT, HCPCS, or RxNorm code), determine whether "
        "the patient's active payer requires prior authorization and which "
        "evidence types must accompany the request. Implements the Da Vinci "
        "Coverage Requirements Discovery (CRD) pattern."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "service_code": {
                "type": "string",
                "description": "CPT/HCPCS/RxNorm code (e.g. '70551' for MRI brain w/o contrast).",
            },
            "service_system": {
                "type": "string",
                "description": "Code system URI (default CPT).",
                "default": "http://www.ama-assn.org/go/cpt",
            },
            "service_display": {
                "type": "string",
                "description": "Human-readable service name.",
            },
            "indication_icd10": {
                "type": "array",
                "items": {"type": "string"},
                "description": "ICD-10 codes that motivate the order.",
                "default": [],
            },
            "payer_id": {
                "type": "string",
                "description": (
                    "Optional override; if omitted, the active Coverage from the "
                    "SHARP context patient is used."
                ),
            },
        },
        "required": ["service_code", "service_display"],
        "additionalProperties": False,
    },
}


async def check_coverage_requirements(
    *,
    service_code: str,
    service_display: str,
    service_system: str = "http://www.ama-assn.org/go/cpt",
    indication_icd10: list[str] | None = None,
    payer_id: str | None = None,
) -> dict[str, Any]:
    ctx = current_sharp_context()
    audit_log(
        "tool.check_coverage_requirements",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        service_code=service_code,
    )

    if not payer_id:
        payer_id = await _resolve_active_payer()

    policy = get_policy_store().lookup(
        payer_id=payer_id or "UNKNOWN", service_code=service_code
    )

    indication_match = True
    if policy.icd10_indications and indication_icd10:
        indication_match = any(
            any(ind.startswith(p) for p in policy.icd10_indications)
            for ind in indication_icd10
        )

    return {
        "pa_required": policy.pa_required,
        "payer": policy.payer,
        "payer_id": policy.payer_id,
        "service": {
            "code": service_code,
            "system": service_system,
            "display": service_display,
        },
        "policy": {
            "summary": policy.criteria_summary,
            "required_evidence": policy.required_evidence,
            "step_therapy": policy.step_therapy,
            "policy_url": policy.policy_url,
            "typical_turnaround_hours": policy.typical_turnaround_hours,
            "appeal_success_rate": policy.appeal_success_rate,
        },
        "indication": {
            "icd10_provided": indication_icd10 or [],
            "covered_indications": policy.icd10_indications,
            "indication_supports_coverage": indication_match,
        },
        "next_action": (
            "submit_pa_request"
            if policy.pa_required and indication_match
            else (
                "no_pa_needed"
                if not policy.pa_required
                else "indication_mismatch_review_needed"
            )
        ),
    }


async def _resolve_active_payer() -> str | None:
    """Fetch the patient's active Coverage and pull a payer identifier."""
    ctx = current_sharp_context()
    patient_ref = (
        ctx.patient_id
        if ctx.patient_id.startswith("Patient/")
        else f"Patient/{ctx.patient_id}"
    )
    async with FhirClient() as fhir:
        coverages = await fhir.search(
            "Coverage", {"beneficiary": patient_ref, "status": "active"}
        )
    if not coverages:
        return None
    cov = coverages[0]
    for p in cov.get("payor", []) or []:
        if ref := p.get("reference"):
            return ref.split("/")[-1]
        if ident := p.get("identifier", {}).get("value"):
            return ident
    return None
