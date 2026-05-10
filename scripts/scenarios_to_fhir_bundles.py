"""Convert AuthBridge demo scenarios into uploadable FHIR R4 transaction Bundles.

The Prompt Opinion Data Import page accepts FHIR Bundles in the form
`{"resourceType": "Bundle", "type": "transaction", "entry": [...]}`. This
script reads each `data/examples/scenario_*.json`, materializes Patient,
Condition, Observation, Procedure, MedicationRequest, AllergyIntolerance,
and Coverage resources from the scenario's `patient_synthetic_record`
field, and writes a Bundle to `data/fhir_bundles/<scenario_id>.bundle.json`
ready to upload via app.promptopinion.ai.

Usage:
    python scripts/scenarios_to_fhir_bundles.py
    # writes data/fhir_bundles/{pembro_nsclc,cardiac_mri_myocarditis,semaglutide_t2dm}.bundle.json
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "data" / "examples"
OUT_DIR = ROOT / "data" / "fhir_bundles"


def _full_url() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


def _patient_resource(patient_record: dict) -> tuple[dict, str]:
    p = patient_record["Patient"]
    full_url = _full_url()
    # No `id` field — the server assigns one during the transaction.
    res = {
        "resourceType": "Patient",
        "name": p.get("name", [{"family": "Demo", "given": ["Patient"]}]),
        "gender": p.get("gender"),
        "birthDate": p.get("birthDate"),
        "active": True,
        "identifier": [
            {
                "system": "https://authbridge.ai/scenario",
                "value": p["id"],
            }
        ],
        "meta": {
            "profile": [
                "http://hl7.org/fhir/us/core/StructureDefinition/us-core-patient"
            ]
        },
    }
    return _entry(_drop_nones(res), full_url, "Patient"), full_url


def _entry(resource: dict, full_url: str, post_url: str) -> dict:
    """All entries use POST so the server assigns IDs (no updateCreate)."""
    return {
        "fullUrl": full_url,
        "resource": resource,
        "request": {"method": "POST", "url": post_url},
    }


def _condition_resources(conditions: list[dict], patient_ref: str) -> list[dict]:
    entries = []
    for c in conditions:
        res = {
            "resourceType": "Condition",
            "clinicalStatus": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                        "code": "active",
                    }
                ]
            },
            "verificationStatus": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
                        "code": "confirmed",
                    }
                ]
            },
            "category": [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/condition-category",
                            "code": "encounter-diagnosis",
                        }
                    ]
                }
            ],
            "code": {
                "coding": [
                    {
                        "system": "http://hl7.org/fhir/sid/icd-10-cm",
                        "code": c["code"],
                        "display": c["display"],
                    }
                ],
                "text": c["display"],
            },
            "subject": {"reference": patient_ref},
            "onsetDateTime": c.get("onset"),
            "meta": {
                "profile": [
                    "http://hl7.org/fhir/us/core/StructureDefinition/us-core-condition-encounter-diagnosis"
                ]
            },
        }
        if c.get("severity"):
            res["severity"] = {"text": c["severity"]}
        entries.append(_entry(_drop_nones(res), _full_url(), "Condition"))
    return entries


def _observation_resources(observations: list[dict], patient_ref: str) -> list[dict]:
    entries = []
    for o in observations:
        res = {
            "resourceType": "Observation",
            "status": "final",
            "category": [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                            "code": "laboratory",
                            "display": "Laboratory",
                        }
                    ]
                }
            ],
            "code": {"text": o["name"]},
            "subject": {"reference": patient_ref},
            "effectiveDateTime": o.get("effective"),
            "meta": {
                "profile": [
                    "http://hl7.org/fhir/us/core/StructureDefinition/us-core-observation-lab"
                ]
            },
        }
        v = o.get("value")
        if isinstance(v, (int, float)):
            unit = o.get("unit")
            qty: dict[str, object] = {"value": v}
            # FHIR rejects empty-string unit/code/system. Only emit them
            # when there's a real unit; for unitless values (e.g. ECOG
            # performance status) ship just the numeric value.
            if unit and unit.strip():
                qty["unit"] = unit
                qty["system"] = "http://unitsofmeasure.org"
                qty["code"] = unit
            res["valueQuantity"] = qty
        else:
            res["valueString"] = str(v)
        if o.get("interpretation"):
            res["interpretation"] = [
                {"text": t} for t in o["interpretation"]
            ]
        entries.append(_entry(_drop_nones(res), _full_url(), "Observation"))
    return entries


def _procedure_resources(procedures: list[dict], patient_ref: str) -> list[dict]:
    entries = []
    for p in procedures:
        res = {
            "resourceType": "Procedure",
            "status": "completed",
            "code": {"text": p["display"]},
            "subject": {"reference": patient_ref},
            "performedDateTime": p.get("performed"),
        }
        if p.get("outcome"):
            res["outcome"] = {"text": p["outcome"]}
        entries.append(_entry(_drop_nones(res), _full_url(), "Procedure"))
    return entries


def _medication_request_resources(meds: list[dict], patient_ref: str) -> list[dict]:
    entries = []
    for m in meds:
        res = {
            "resourceType": "MedicationRequest",
            "status": m.get("status", "active"),
            "intent": "order",
            "medicationCodeableConcept": {"text": m["display"]},
            "subject": {"reference": patient_ref},
            "authoredOn": m.get("authored_on"),
            "meta": {
                "profile": [
                    "http://hl7.org/fhir/us/core/StructureDefinition/us-core-medicationrequest"
                ]
            },
        }
        if m.get("stopped_at"):
            res["statusReason"] = {"text": m["stopped_at"]}
        entries.append(_entry(_drop_nones(res), _full_url(), "MedicationRequest"))
    return entries


def _allergy_resources(allergies: list[dict], patient_ref: str) -> list[dict]:
    entries = []
    for a in allergies:
        res = {
            "resourceType": "AllergyIntolerance",
            "clinicalStatus": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                        "code": "active",
                    }
                ]
            },
            "code": {"text": a["display"]},
            "patient": {"reference": patient_ref},
            "criticality": a.get("criticality", "low"),
        }
        entries.append(_entry(_drop_nones(res), _full_url(), "AllergyIntolerance"))
    return entries


def _coverage_resources(cov: dict, patient_ref: str) -> list[dict]:
    if not cov:
        return []
    res = {
        "resourceType": "Coverage",
        "status": "active",
        "type": {"text": "Commercial"},
        "subscriberId": cov.get("subscriber_id"),
        "beneficiary": {"reference": patient_ref},
        "payor": [{"display": cov.get("payer_display", "Unknown payer")}],
    }
    return [_entry(_drop_nones(res), _full_url(), "Coverage")]


def _drop_nones(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def build_bundle(scenario: dict) -> dict:
    record = scenario["patient_synthetic_record"]

    entries: list[dict] = []
    pat_entry, patient_full_url = _patient_resource(record)
    entries.append(pat_entry)
    # Children reference the patient by its `fullUrl` (urn:uuid:...), which
    # the FHIR server resolves at transaction time. This is the canonical
    # transaction Bundle pattern when no IDs are pre-assigned.
    patient_ref = patient_full_url
    entries.extend(_condition_resources(record.get("Conditions", []), patient_ref))
    entries.extend(_observation_resources(record.get("Observations", []), patient_ref))
    entries.extend(_procedure_resources(record.get("Procedures", []), patient_ref))
    entries.extend(
        _medication_request_resources(record.get("MedicationRequests", []), patient_ref)
    )
    entries.extend(
        _allergy_resources(record.get("AllergyIntolerances", []), patient_ref)
    )
    entries.extend(_coverage_resources(record.get("Coverage") or {}, patient_ref))

    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "timestamp": "2026-05-10T00:00:00Z",
        "entry": entries,
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(EXAMPLES.glob("scenario_*.json"))
    if not files:
        print(f"no scenario files found in {EXAMPLES}", file=sys.stderr)
        return 1

    for path in files:
        scenario = json.loads(path.read_text())
        bundle = build_bundle(scenario)
        out = OUT_DIR / f"{scenario['scenario_id']}.bundle.json"
        out.write_text(json.dumps(bundle, indent=2))
        print(f"  wrote {out.relative_to(ROOT)}  ({len(bundle['entry'])} resources)")
    print(f"\nUpload these JSON files via app.promptopinion.ai → Patient Data → Import → Upload a FHIR Bundle.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
