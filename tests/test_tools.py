"""Smoke tests for the AuthBridge tools.

Run with `pytest -v`. These tests use the in-process FHIR mock from the
demo runner — no network, no API key required (Claude calls are stubbed).
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Make src/ importable when run with bare `pytest` from the project root.
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def test_sharp_context_scope_check():
    from authbridge.sharp_context import SharpContext, SharpUser

    ctx = SharpContext(
        version="0.1",
        patient_id="Patient/test-1",
        fhir_base_url="https://x/y/R4",
        access_token="t",
        scopes=["patient/*.read", "user/Task.write"],
        user=SharpUser(id="Practitioner/1"),
    )
    assert ctx.has_scope("patient/Condition.read")
    assert ctx.has_scope("patient/MedicationRequest.read")
    assert ctx.has_scope("user/Task.write")
    assert not ctx.has_scope("user/Coverage.write")


def test_policy_store_lookup():
    from authbridge.policy_store import get_policy_store

    store = get_policy_store()
    aetna = store.lookup(payer_id="AETNA", service_code="J9271")
    assert aetna is not None
    assert aetna.pa_required
    assert "PD-L1" in " ".join(aetna.required_evidence)
    assert "C34" in aetna.icd10_indications


def test_policy_store_default_fallback():
    from authbridge.policy_store import get_policy_store

    store = get_policy_store()
    unknown = store.lookup(payer_id="UNKNOWN_PAYER", service_code="99999")
    assert unknown is not None
    assert unknown.pa_required  # default is conservative


def test_demo_runs_pembro_scenario_without_anthropic_key():
    """Verifies the full pipeline executes end-to-end with a stubbed letter."""
    os.environ.pop("ANTHROPIC_API_KEY", None)
    os.environ["DEMO_MODE"] = "true"

    from authbridge.demo import run_scenario

    result = asyncio.run(run_scenario("pembro_nsclc"))
    assert result["scenario"] == "pembro_nsclc"
    transcript = result["transcript"]
    tool_names = [step["tool"] for step in transcript]
    assert "get_patient_pa_context" in tool_names
    assert "check_coverage_requirements" in tool_names
    assert "gather_clinical_evidence" in tool_names
    assert "generate_pa_justification" in tool_names
    assert "submit_pa_request" in tool_names
    assert "check_pa_status" in tool_names


def test_audit_log_writes_records(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    # Reset the cached path
    from authbridge import audit as audit_mod
    audit_mod._path = None

    from authbridge.audit import audit_log

    audit_log("test.event", trace_id="t-1", patient="Patient/x")
    log_path = tmp_path / "audit.jsonl"
    assert log_path.exists()
    body = log_path.read_text()
    assert "test.event" in body
    assert "Patient/x" in body
