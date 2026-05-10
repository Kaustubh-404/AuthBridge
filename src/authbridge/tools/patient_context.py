"""Tool 1: get_patient_pa_context.

Pulls the FHIR slice that any prior-authorization decision needs:
demographics, active conditions, medications, allergies, recent labs and
imaging, encounters, and active coverage. Returned in a compact, LLM-ready
shape (not raw FHIR — that would burn tokens).

The agent calls this first; downstream tools reuse the returned bundle so we
only pay the FHIR round-trip once.
"""

from __future__ import annotations

import logging
from typing import Any

from ..audit import audit_log
from ..fhir_client import FhirClient
from ..sharp_context import current_sharp_context

logger = logging.getLogger(__name__)


GET_PATIENT_PA_CONTEXT_SCHEMA = {
    "name": "get_patient_pa_context",
    "description": (
        "Fetch the patient's relevant FHIR slice for a prior-authorization "
        "decision: demographics, active problems, medications, allergies, "
        "recent vitals/labs, recent imaging, encounters, and coverage. The "
        "patient identity and FHIR endpoint are taken from the active SHARP "
        "context — no patient_id argument is required (or accepted)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "lookback_months": {
                "type": "integer",
                "description": "How far back to pull encounters and observations. Default 24.",
                "default": 24,
                "minimum": 1,
                "maximum": 120,
            },
            "include_documents": {
                "type": "boolean",
                "description": "Whether to include DocumentReference entries (default true).",
                "default": True,
            },
        },
        "additionalProperties": False,
    },
}


async def get_patient_pa_context(
    *,
    lookback_months: int = 24,
    include_documents: bool = True,
) -> dict[str, Any]:
    ctx = current_sharp_context()
    audit_log(
        "tool.get_patient_pa_context",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
        user=ctx.user.id if ctx.user else None,
    )

    include = [
        "Condition",
        "MedicationRequest",
        "AllergyIntolerance",
        "Observation",
        "Procedure",
        "Encounter",
        "Coverage",
    ]
    if include_documents:
        include.append("DocumentReference")

    async with FhirClient() as fhir:
        record = await fhir.patient_record(include=tuple(include))

    return _summarize(record, lookback_months=lookback_months)


# --------------------------------------------------------------------- shape


def _summarize(record: dict[str, list[dict[str, Any]]], *, lookback_months: int) -> dict[str, Any]:
    patients = record.get("Patient", [])
    p = patients[0] if patients else {}
    out: dict[str, Any] = {
        "patient": _patient_summary(p),
        "active_problems": _conditions(record.get("Condition", [])),
        "active_medications": _medications(record.get("MedicationRequest", [])),
        "allergies": _allergies(record.get("AllergyIntolerance", [])),
        "recent_observations": _observations(record.get("Observation", [])),
        "recent_procedures": _procedures(record.get("Procedure", [])),
        "encounters": _encounters(record.get("Encounter", [])),
        "coverage": _coverages(record.get("Coverage", [])),
        "documents": _documents(record.get("DocumentReference", [])),
    }
    out["counts"] = {k: (len(v) if isinstance(v, list) else 1) for k, v in out.items()}
    out["lookback_months"] = lookback_months
    return out


def _name(p: dict[str, Any]) -> str:
    if not (names := p.get("name")):
        return "Unknown"
    n = names[0]
    given = " ".join(n.get("given", []))
    family = n.get("family", "")
    return f"{given} {family}".strip() or "Unknown"


def _patient_summary(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": p.get("id"),
        "reference": f"Patient/{p.get('id')}" if p.get("id") else None,
        "name": _name(p),
        "gender": p.get("gender"),
        "birth_date": p.get("birthDate"),
        "active": p.get("active", True),
    }


def _coding_text(cc: dict[str, Any] | None) -> str | None:
    if not cc:
        return None
    if t := cc.get("text"):
        return t
    for c in cc.get("coding", []) or []:
        if d := c.get("display"):
            return d
    return None


def _coding_codes(cc: dict[str, Any] | None) -> list[dict[str, str]]:
    if not cc:
        return []
    return [
        {"system": c.get("system", ""), "code": c.get("code", "")}
        for c in cc.get("coding", []) or []
        if c.get("code")
    ]


def _conditions(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in items:
        clinical = _coding_text(c.get("clinicalStatus"))
        if clinical and clinical.lower() not in {"active", "recurrence", "relapse"}:
            continue
        out.append(
            {
                "display": _coding_text(c.get("code")) or "Unknown condition",
                "codes": _coding_codes(c.get("code")),
                "onset": c.get("onsetDateTime") or c.get("recordedDate"),
                "severity": _coding_text(c.get("severity")),
                "category": [_coding_text(cat) for cat in c.get("category", [])],
            }
        )
    return out


def _medications(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in items:
        if (m.get("status") or "").lower() not in {"active", "completed", ""}:
            continue
        med = _coding_text(m.get("medicationCodeableConcept")) or "Unknown medication"
        dosage = []
        for d in m.get("dosageInstruction", []) or []:
            if t := d.get("text"):
                dosage.append(t)
        out.append(
            {
                "display": med,
                "codes": _coding_codes(m.get("medicationCodeableConcept")),
                "status": m.get("status"),
                "authored_on": m.get("authoredOn"),
                "dosage": dosage,
            }
        )
    return out


def _allergies(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "display": _coding_text(a.get("code")) or "Unknown allergen",
            "criticality": a.get("criticality"),
            "reactions": [
                _coding_text(r.get("manifestation", [{}])[0])
                for r in a.get("reaction", []) or []
            ],
        }
        for a in items
    ]


def _observations(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for o in items[:50]:
        v = o.get("valueQuantity") or {}
        out.append(
            {
                "display": _coding_text(o.get("code")) or "Observation",
                "codes": _coding_codes(o.get("code")),
                "value": v.get("value"),
                "unit": v.get("unit"),
                "effective": o.get("effectiveDateTime") or o.get("issued"),
                "interpretation": [
                    _coding_text(i) for i in o.get("interpretation", []) or []
                ],
            }
        )
    return out


def _procedures(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "display": _coding_text(p.get("code")) or "Procedure",
            "codes": _coding_codes(p.get("code")),
            "performed": p.get("performedDateTime")
            or (p.get("performedPeriod") or {}).get("start"),
            "status": p.get("status"),
        }
        for p in items[:30]
    ]


def _encounters(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": e.get("id"),
            "type": [_coding_text(t) for t in e.get("type", [])],
            "class": _coding_text(e.get("class") if isinstance(e.get("class"), dict) else None)
            or (e.get("class") or {}).get("code"),
            "period_start": (e.get("period") or {}).get("start"),
            "period_end": (e.get("period") or {}).get("end"),
            "reason": [_coding_text(r) for r in e.get("reasonCode", [])],
        }
        for e in items[:20]
    ]


def _coverages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for c in items:
        payor_refs = []
        for p in c.get("payor", []) or []:
            if ref := p.get("reference"):
                payor_refs.append(ref)
            if d := p.get("display"):
                payor_refs.append(d)
        out.append(
            {
                "id": c.get("id"),
                "status": c.get("status"),
                "type": _coding_text(c.get("type")),
                "subscriber_id": c.get("subscriberId"),
                "payor": payor_refs,
                "period_start": (c.get("period") or {}).get("start"),
                "period_end": (c.get("period") or {}).get("end"),
                "class": [
                    {"type": _coding_text(cl.get("type")), "value": cl.get("value")}
                    for cl in c.get("class", []) or []
                ],
            }
        )
    return out


def _documents(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for d in items[:10]:
        out.append(
            {
                "id": d.get("id"),
                "type": _coding_text(d.get("type")),
                "category": [_coding_text(c) for c in d.get("category", [])],
                "date": d.get("date"),
                "description": d.get("description"),
            }
        )
    return out
