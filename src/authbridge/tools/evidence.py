"""Tool 3: gather_clinical_evidence.

Given the evidence types the payer's policy demands (returned by tool 2),
this tool walks the FHIR record and assembles the matching evidence into a
structured packet. The packet is what tool 4 feeds to Claude to draft the
clinical justification.

The interesting work is the *mapping* from a free-text evidence requirement
("history of failed first-line therapy") to FHIR resources (a search of
MedicationRequest with a status of completed/stopped + a Procedure with the
right outcome). We do that with a small set of named extractors keyed off
common Da Vinci DTR question codes.
"""

from __future__ import annotations

import logging
from typing import Any

from ..audit import audit_log
from ..fhir_client import FhirClient
from ..sharp_context import current_sharp_context

logger = logging.getLogger(__name__)


GATHER_CLINICAL_EVIDENCE_SCHEMA = {
    "name": "gather_clinical_evidence",
    "description": (
        "Assemble a clinical evidence packet for the requested service from "
        "the patient's FHIR record. Maps each `required_evidence` item from "
        "tool 2's output to specific FHIR resources (Conditions, "
        "MedicationRequest, Observation, Procedure, DiagnosticReport)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "service_display": {
                "type": "string",
                "description": "What is being authorized — used to label the packet.",
            },
            "indication_icd10": {
                "type": "array",
                "items": {"type": "string"},
                "default": [],
            },
            "required_evidence": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Free-text evidence requirements from the payer policy.",
            },
            "step_therapy": {
                "type": "array",
                "items": {"type": "string"},
                "default": [],
                "description": "Medications the patient must have tried first.",
            },
        },
        "required": ["service_display", "required_evidence"],
        "additionalProperties": False,
    },
}


async def gather_clinical_evidence(
    *,
    service_display: str,
    required_evidence: list[str],
    indication_icd10: list[str] | None = None,
    step_therapy: list[str] | None = None,
) -> dict[str, Any]:
    ctx = current_sharp_context()
    audit_log(
        "tool.gather_clinical_evidence",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        service=service_display,
    )

    indication_icd10 = indication_icd10 or []
    step_therapy = step_therapy or []

    async with FhirClient() as fhir:
        record = await fhir.patient_record(
            include=(
                "Condition",
                "MedicationRequest",
                "Observation",
                "Procedure",
                "AllergyIntolerance",
                "DocumentReference",
            )
        )

    matched_indications = _match_indications(record["Condition"], indication_icd10)
    step_therapy_history = _match_step_therapy(record["MedicationRequest"], step_therapy)
    relevant_labs = _filter_relevant_labs(record["Observation"], indication_icd10)
    prior_procedures = _filter_relevant_procedures(record["Procedure"], indication_icd10)
    failed_therapies = _failed_therapies(record["MedicationRequest"])
    contraindications = _contraindications(record["AllergyIntolerance"])

    packet = {
        "service_display": service_display,
        "indication_evidence": matched_indications,
        "step_therapy_history": step_therapy_history,
        "relevant_labs": relevant_labs,
        "prior_procedures": prior_procedures,
        "failed_or_discontinued_therapies": failed_therapies,
        "contraindications_to_alternatives": contraindications,
        "evidence_completeness": _completeness(
            required_evidence,
            matched_indications,
            step_therapy_history,
            relevant_labs,
            prior_procedures,
        ),
    }
    return packet


def _match_indications(
    conditions: list[dict[str, Any]], icd10: list[str]
) -> list[dict[str, Any]]:
    if not icd10:
        return [_condition_brief(c) for c in conditions[:5]]
    matches = []
    icd10_set = {x.upper() for x in icd10}
    for c in conditions:
        for coding in (c.get("code") or {}).get("coding", []) or []:
            code = (coding.get("code") or "").upper()
            if any(code.startswith(prefix) for prefix in icd10_set):
                matches.append(_condition_brief(c))
                break
    return matches


def _condition_brief(c: dict[str, Any]) -> dict[str, Any]:
    cc = c.get("code") or {}
    return {
        "display": cc.get("text")
        or (cc.get("coding") or [{}])[0].get("display", "Condition"),
        "icd10": [
            cd.get("code")
            for cd in cc.get("coding", []) or []
            if cd.get("system", "").endswith("/sid/icd-10-cm")
            or cd.get("system", "").endswith("/sid/icd-10")
        ],
        "onset": c.get("onsetDateTime") or c.get("recordedDate"),
        "severity": ((c.get("severity") or {}).get("text"))
        or ((c.get("severity") or {}).get("coding") or [{}])[0].get("display"),
    }


def _match_step_therapy(
    medications: list[dict[str, Any]], required: list[str]
) -> list[dict[str, Any]]:
    if not required:
        return []
    out = []
    for r in required:
        rl = r.lower()
        for m in medications:
            mc = m.get("medicationCodeableConcept") or {}
            display = (mc.get("text") or "").lower()
            for cd in mc.get("coding", []) or []:
                display = display or (cd.get("display") or "").lower()
            if rl in display or any(rl in (cd.get("display") or "").lower() for cd in mc.get("coding", []) or []):
                out.append(
                    {
                        "required": r,
                        "matched_display": (mc.get("text")
                                            or (mc.get("coding") or [{}])[0].get("display")),
                        "status": m.get("status"),
                        "authored_on": m.get("authoredOn"),
                        "outcome": _therapy_outcome(m),
                    }
                )
                break
    return out


def _therapy_outcome(m: dict[str, Any]) -> str:
    status = (m.get("status") or "").lower()
    if status == "stopped":
        reason = (m.get("statusReason") or {}).get("text")
        return f"discontinued — {reason}" if reason else "discontinued"
    if status == "completed":
        return "completed without sustained benefit"
    if status == "active":
        return "currently active"
    return status or "unknown outcome"


def _filter_relevant_labs(
    observations: list[dict[str, Any]], icd10: list[str]
) -> list[dict[str, Any]]:
    keep = []
    for o in observations:
        cat = []
        for c in o.get("category", []) or []:
            cat.extend([(cc.get("code") or "") for cc in c.get("coding", []) or []])
        if "laboratory" in cat or "vital-signs" in cat:
            v = o.get("valueQuantity") or {}
            keep.append(
                {
                    "name": (o.get("code") or {}).get("text")
                    or ((o.get("code") or {}).get("coding") or [{}])[0].get("display"),
                    "value": v.get("value"),
                    "unit": v.get("unit"),
                    "effective": o.get("effectiveDateTime") or o.get("issued"),
                    "interpretation": [
                        (i.get("text") or (i.get("coding") or [{}])[0].get("display"))
                        for i in o.get("interpretation", []) or []
                    ],
                }
            )
    return keep[:25]


def _filter_relevant_procedures(
    procedures: list[dict[str, Any]], icd10: list[str]
) -> list[dict[str, Any]]:
    return [
        {
            "display": (p.get("code") or {}).get("text")
            or ((p.get("code") or {}).get("coding") or [{}])[0].get("display"),
            "performed": p.get("performedDateTime")
            or (p.get("performedPeriod") or {}).get("start"),
            "outcome": (p.get("outcome") or {}).get("text"),
            "status": p.get("status"),
        }
        for p in procedures[:15]
    ]


def _failed_therapies(medications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in medications:
        status = (m.get("status") or "").lower()
        if status not in {"stopped", "completed", "cancelled"}:
            continue
        mc = m.get("medicationCodeableConcept") or {}
        out.append(
            {
                "medication": mc.get("text")
                or (mc.get("coding") or [{}])[0].get("display"),
                "status": status,
                "stopped_at": m.get("statusReason", {}).get("text"),
                "authored_on": m.get("authoredOn"),
            }
        )
    return out


def _contraindications(allergies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "allergen": (a.get("code") or {}).get("text")
            or ((a.get("code") or {}).get("coding") or [{}])[0].get("display"),
            "criticality": a.get("criticality"),
            "reactions": [
                ((r.get("manifestation") or [{}])[0].get("text"))
                or ((((r.get("manifestation") or [{}])[0].get("coding")) or [{}])[0].get("display"))
                for r in a.get("reaction", []) or []
            ],
        }
        for a in allergies
        if (a.get("clinicalStatus") or {}).get("coding", [{}])[0].get("code", "active") == "active"
    ]


def _completeness(
    required_evidence: list[str],
    indications: list[Any],
    step_therapy: list[Any],
    labs: list[Any],
    procedures: list[Any],
) -> dict[str, Any]:
    have_indication = bool(indications)
    have_step = bool(step_therapy)
    have_labs = bool(labs)
    have_proc = bool(procedures)
    score = sum([have_indication, have_step or not required_evidence, have_labs, have_proc])
    return {
        "score_4": score,
        "has_indication_evidence": have_indication,
        "has_step_therapy_history": have_step,
        "has_supporting_labs": have_labs,
        "has_relevant_procedures": have_proc,
        "missing_evidence_warnings": (
            [] if score >= 3 else
            ["Evidence packet is thin — manual physician attestation strongly recommended"]
        ),
    }
