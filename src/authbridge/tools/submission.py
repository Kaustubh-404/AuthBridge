"""Tool 5: submit_pa_request.

Builds a Da Vinci PAS (Prior Authorization Support) Bundle and POSTs it to
the payer's $submit endpoint. PAS is the FHIR-native replacement for the
X12 278 transaction; CMS-0057-F mandates its support by Jan 1 2027.

In demo mode (DEMO_MODE=true) we simulate the payer response — we still
build the full Bundle and write it to the FHIR server as a Task so the
audit trail is real, we just don't actually call an external payer.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from ..audit import audit_log
from ..fhir_client import FhirClient
from ..sharp_context import current_sharp_context

logger = logging.getLogger(__name__)


SUBMIT_PA_REQUEST_SCHEMA = {
    "name": "submit_pa_request",
    "description": (
        "Construct a Da Vinci PAS Bundle (Claim + supporting resources) for "
        "the prior-authorization request and submit it. In demo mode the "
        "Bundle is written to the FHIR server as a Task with status "
        "'requested' so the workflow can be observed end-to-end without a "
        "live payer endpoint. The submitted policy and evidence are also "
        "stashed in an in-process store so the shadow payer can render a "
        "reasoned decision when check_pa_status is called."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "service_code": {"type": "string"},
            "service_system": {
                "type": "string",
                "default": "http://www.ama-assn.org/go/cpt",
            },
            "service_display": {"type": "string"},
            "indication_icd10": {
                "type": "array",
                "items": {"type": "string"},
                "default": [],
            },
            "payer_id": {"type": "string"},
            "justification_letter": {
                "type": "string",
                "description": "The narrative produced by tool 4.",
            },
            "payer_policy_summary": {
                "type": "string",
                "description": (
                    "The payer's published criteria summary (returned by tool 2). "
                    "Used by the shadow payer to render a reasoned decision."
                ),
                "default": "",
            },
            "evidence_packet": {
                "type": "object",
                "description": (
                    "The evidence packet returned by tool 3. Carried with the "
                    "submission so check_pa_status can evaluate the case."
                ),
                "default": {},
            },
            "evidence_resource_refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "References to supporting FHIR resources "
                    "(e.g. 'Condition/c-1', 'Observation/o-2')."
                ),
                "default": [],
            },
            "ordering_provider_npi": {"type": "string"},
        },
        "required": [
            "service_code",
            "service_display",
            "payer_id",
            "justification_letter",
        ],
        "additionalProperties": False,
    },
}


async def submit_pa_request(
    *,
    service_code: str,
    service_display: str,
    payer_id: str,
    justification_letter: str,
    service_system: str = "http://www.ama-assn.org/go/cpt",
    indication_icd10: list[str] | None = None,
    evidence_resource_refs: list[str] | None = None,
    ordering_provider_npi: str | None = None,
    payer_policy_summary: str = "",
    evidence_packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ctx = current_sharp_context()
    indication_icd10 = indication_icd10 or []
    evidence_resource_refs = evidence_resource_refs or []
    evidence_packet = evidence_packet or {}

    audit_log(
        "tool.submit_pa_request",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        service_code=service_code,
        payer=payer_id,
    )

    bundle = _build_pas_bundle(
        ctx=ctx,
        service_code=service_code,
        service_system=service_system,
        service_display=service_display,
        indication_icd10=indication_icd10,
        payer_id=payer_id,
        justification_letter=justification_letter,
        evidence_refs=evidence_resource_refs,
        ordering_provider_npi=ordering_provider_npi,
    )

    demo_mode = os.environ.get("DEMO_MODE", "true").lower() in {"1", "true", "yes"}
    submission_id = uuid.uuid4().hex[:12]

    # Stash the submission so the shadow payer (called by check_pa_status)
    # can render a reasoned decision against the actual policy + evidence.
    from ..submission_store import SubmissionRecord, put as _store_put

    _store_put(
        SubmissionRecord(
            submission_id=submission_id,
            payer_id=payer_id,
            service_code=service_code,
            service_display=service_display,
            indication_icd10=indication_icd10,
            payer_policy_summary=payer_policy_summary,
            evidence_packet=evidence_packet,
            justification_letter=justification_letter,
            bundle=bundle,
        )
    )

    if demo_mode:
        # Persist a Task to the FHIR server so the workflow is observable.
        task = _build_tracking_task(
            ctx=ctx,
            submission_id=submission_id,
            service_display=service_display,
            payer_id=payer_id,
        )
        try:
            async with FhirClient() as fhir:
                created_task = await fhir.create(task)
            task_ref = f"Task/{created_task.get('id', submission_id)}"
        except Exception as e:
            logger.warning("demo Task creation failed: %s — using mock ref", e)
            task_ref = f"Task/{submission_id}"
        return {
            "submission_id": submission_id,
            "status": "submitted-demo",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
            "tracking_resource": task_ref,
            "payer_id": payer_id,
            "expected_decision_window_hours": 72,
            "bundle_resource_count": len(bundle["entry"]),
            "bundle_size_bytes": len(str(bundle)),
            "wire_format": "Da Vinci PAS Bundle (FHIR R4)",
            "next_action": "check_pa_status",
            "demo_mode": True,
        }

    # Real submission — POST the Bundle as a transaction to the payer.
    async with FhirClient() as fhir:
        response = await fhir.transaction(bundle)
    return {
        "submission_id": submission_id,
        "status": "submitted",
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "payer_response": response,
        "next_action": "check_pa_status",
        "demo_mode": False,
    }


# --------------------------------------------------------------- bundle build


def _build_pas_bundle(
    *,
    ctx,
    service_code: str,
    service_system: str,
    service_display: str,
    indication_icd10: list[str],
    payer_id: str,
    justification_letter: str,
    evidence_refs: list[str],
    ordering_provider_npi: str | None,
) -> dict[str, Any]:
    """Construct the PAS Bundle skeleton.

    A production-grade implementation would profile each entry against the
    Da Vinci PAS profiles (PASClaim, PASClaimItem, PASClaimDiagnosis, etc.).
    For the hackathon we ship a structurally valid R4 Bundle with the right
    profiles declared in `meta.profile`.
    """
    patient_ref = (
        ctx.patient_id
        if ctx.patient_id.startswith("Patient/")
        else f"Patient/{ctx.patient_id}"
    )
    bundle_id = uuid.uuid4().hex
    claim_id = uuid.uuid4().hex
    org_id = uuid.uuid4().hex

    diagnoses = [
        {
            "sequence": i + 1,
            "diagnosisCodeableConcept": {
                "coding": [
                    {
                        "system": "http://hl7.org/fhir/sid/icd-10-cm",
                        "code": code,
                    }
                ]
            },
            "type": [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/ex-diagnosistype",
                            "code": "principal" if i == 0 else "secondary",
                        }
                    ]
                }
            ],
        }
        for i, code in enumerate(indication_icd10)
    ]

    claim = {
        "fullUrl": f"urn:uuid:{claim_id}",
        "resource": {
            "resourceType": "Claim",
            "id": claim_id,
            "meta": {
                "profile": [
                    "http://hl7.org/fhir/us/davinci-pas/StructureDefinition/profile-claim"
                ]
            },
            "status": "active",
            "type": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/claim-type",
                        "code": "professional",
                    }
                ]
            },
            "use": "preauthorization",
            "patient": {"reference": patient_ref},
            "created": datetime.now(timezone.utc).isoformat(),
            "provider": (
                {
                    "identifier": {
                        "system": "http://hl7.org/fhir/sid/us-npi",
                        "value": ordering_provider_npi,
                    }
                }
                if ordering_provider_npi
                else {"reference": f"Organization/{org_id}"}
            ),
            "priority": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/processpriority",
                        "code": "normal",
                    }
                ]
            },
            "insurance": [
                {
                    "sequence": 1,
                    "focal": True,
                    "coverage": {"display": f"Coverage with payer {payer_id}"},
                }
            ],
            "diagnosis": diagnoses,
            "item": [
                {
                    "sequence": 1,
                    "productOrService": {
                        "coding": [
                            {
                                "system": service_system,
                                "code": service_code,
                                "display": service_display,
                            }
                        ]
                    },
                    "diagnosisSequence": [d["sequence"] for d in diagnoses] or [1],
                }
            ],
            "supportingInfo": [
                {
                    "sequence": idx + 1,
                    "category": {
                        "coding": [
                            {
                                "system": "http://terminology.hl7.org/CodeSystem/claiminformationcategory",
                                "code": "info",
                            }
                        ]
                    },
                    "valueReference": {"reference": ref},
                }
                for idx, ref in enumerate(evidence_refs)
            ],
        },
        "request": {"method": "POST", "url": "Claim"},
    }

    # Embed the LLM-drafted justification as a Communication so it travels
    # in the same Bundle.
    comm_id = uuid.uuid4().hex
    comm = {
        "fullUrl": f"urn:uuid:{comm_id}",
        "resource": {
            "resourceType": "Communication",
            "id": comm_id,
            "status": "completed",
            "category": [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/communication-category",
                            "code": "instruction",
                            "display": "Clinical justification for prior authorization",
                        }
                    ]
                }
            ],
            "subject": {"reference": patient_ref},
            "about": [{"reference": f"Claim/{claim_id}"}],
            "sent": datetime.now(timezone.utc).isoformat(),
            "payload": [{"contentString": justification_letter}],
        },
        "request": {"method": "POST", "url": "Communication"},
    }

    return {
        "resourceType": "Bundle",
        "id": bundle_id,
        "meta": {
            "profile": [
                "http://hl7.org/fhir/us/davinci-pas/StructureDefinition/profile-pas-request-bundle"
            ]
        },
        "type": "transaction",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "entry": [claim, comm],
    }


def _build_tracking_task(
    *, ctx, submission_id: str, service_display: str, payer_id: str
) -> dict[str, Any]:
    patient_ref = (
        ctx.patient_id
        if ctx.patient_id.startswith("Patient/")
        else f"Patient/{ctx.patient_id}"
    )
    return {
        "resourceType": "Task",
        "status": "requested",
        "intent": "order",
        "priority": "routine",
        "code": {
            "coding": [
                {
                    "system": "http://hl7.org/fhir/CodeSystem/task-code",
                    "code": "approve",
                    "display": "Approve the focal resource",
                }
            ],
            "text": f"Prior authorization: {service_display}",
        },
        "description": (
            f"AuthBridge PA submission {submission_id} to payer {payer_id}. "
            f"Service: {service_display}."
        ),
        "for": {"reference": patient_ref},
        "authoredOn": datetime.now(timezone.utc).isoformat(),
        "identifier": [
            {
                "system": "https://authbridge.ai/submission",
                "value": submission_id,
            }
        ],
        "businessStatus": {"text": "submitted-demo"},
    }
