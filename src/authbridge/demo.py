"""End-to-end demo runner.

Runs a complete prior-authorization flow against a SHARP context backed by
an in-process FHIR mock loaded from data/examples/. Use this to:

  * Generate the demo video script content.
  * Smoke-test the agent without standing up an EHR.
  * Show judges the workflow works without depending on a live FHIR server.

Usage:
    python -m authbridge.demo --scenario pembro_nsclc
    python -m authbridge.demo --scenario cardiac_mri_myocarditis
    python -m authbridge.demo --scenario semaglutide_t2dm --simulate-denial

Each run prints a colored, judge-ready transcript of the agent's tool calls
and final decision.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from .sharp_context import SharpContext, SharpUser, bind_sharp_context, reset_sharp_context

console = Console()

EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "data" / "examples"

DEFAULT_SCENARIOS = ["pembro_nsclc", "cardiac_mri_myocarditis", "semaglutide_t2dm"]


# --------------------------------------------------------------- FHIR mock


@dataclass
class _MockFhir:
    """In-process FHIR R4 server good enough for AuthBridge's needs."""

    patient: dict[str, Any]
    bundles: dict[str, list[dict[str, Any]]]
    base_url: str = "https://demo.fhir.local/R4"
    posted: list[dict[str, Any]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.posted = []

    async def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        path = url.path
        params = dict(url.params)

        if request.method == "GET" and path.endswith(f"/Patient/{self.patient['id']}"):
            return httpx.Response(200, json=self.patient)

        if request.method == "GET":
            for rtype, items in self.bundles.items():
                if path.endswith(f"/{rtype}"):
                    return httpx.Response(
                        200, json=_bundle(items)
                    )
            return httpx.Response(200, json=_bundle([]))

        if request.method == "POST":
            try:
                body = json.loads(request.content)
            except Exception:
                body = {}
            self.posted.append({"path": path, "body": body})
            assigned_id = f"created-{len(self.posted):04d}"
            response = dict(body)
            response["id"] = assigned_id
            return httpx.Response(201, json=response)

        return httpx.Response(405)


def _bundle(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "resourceType": "Bundle",
        "type": "searchset",
        "total": len(items),
        "entry": [{"resource": r} for r in items],
    }


def _build_mock_record(patient_record: dict[str, Any]) -> _MockFhir:
    pid = patient_record["Patient"]["id"]

    conditions = []
    for i, c in enumerate(patient_record.get("Conditions", [])):
        conditions.append(
            {
                "resourceType": "Condition",
                "id": f"cond-{i}",
                "subject": {"reference": f"Patient/{pid}"},
                "code": {
                    "text": c["display"],
                    "coding": [
                        {
                            "system": "http://hl7.org/fhir/sid/icd-10-cm",
                            "code": c["code"],
                            "display": c["display"],
                        }
                    ],
                },
                "clinicalStatus": {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                            "code": "active",
                        }
                    ]
                },
                "onsetDateTime": c.get("onset"),
                "severity": (
                    {"text": c["severity"]} if c.get("severity") else None
                ),
            }
        )

    observations = []
    for i, o in enumerate(patient_record.get("Observations", [])):
        obs: dict[str, Any] = {
            "resourceType": "Observation",
            "id": f"obs-{i}",
            "status": "final",
            "subject": {"reference": f"Patient/{pid}"},
            "code": {"text": o["name"]},
            "effectiveDateTime": o.get("effective"),
            "category": [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                            "code": "laboratory",
                        }
                    ]
                }
            ],
        }
        if isinstance(o.get("value"), (int, float)):
            obs["valueQuantity"] = {"value": o["value"], "unit": o.get("unit", "")}
        else:
            obs["valueString"] = str(o["value"])
        if o.get("interpretation"):
            obs["interpretation"] = [{"text": t} for t in o["interpretation"]]
        observations.append(obs)

    procedures = []
    for i, p in enumerate(patient_record.get("Procedures", [])):
        procedures.append(
            {
                "resourceType": "Procedure",
                "id": f"proc-{i}",
                "status": "completed",
                "subject": {"reference": f"Patient/{pid}"},
                "code": {"text": p["display"]},
                "performedDateTime": p.get("performed"),
                "outcome": {"text": p.get("outcome")} if p.get("outcome") else None,
            }
        )

    medications = []
    for i, m in enumerate(patient_record.get("MedicationRequests", [])):
        medications.append(
            {
                "resourceType": "MedicationRequest",
                "id": f"med-{i}",
                "status": m.get("status", "active"),
                "intent": "order",
                "subject": {"reference": f"Patient/{pid}"},
                "medicationCodeableConcept": {"text": m["display"]},
                "authoredOn": m.get("authored_on"),
                "statusReason": (
                    {"text": m["stopped_at"]} if m.get("stopped_at") else None
                ),
            }
        )

    allergies = []
    for i, a in enumerate(patient_record.get("AllergyIntolerances", [])):
        allergies.append(
            {
                "resourceType": "AllergyIntolerance",
                "id": f"alg-{i}",
                "patient": {"reference": f"Patient/{pid}"},
                "code": {"text": a["display"]},
                "criticality": a.get("criticality", "low"),
                "clinicalStatus": {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                            "code": "active",
                        }
                    ]
                },
            }
        )

    cov = patient_record.get("Coverage") or {}
    coverages = [
        {
            "resourceType": "Coverage",
            "id": "cov-1",
            "status": "active",
            "beneficiary": {"reference": f"Patient/{pid}"},
            "subscriberId": cov.get("subscriber_id"),
            "payor": [{"display": cov.get("payer_display", "Unknown payer")}],
            "type": {"text": "Commercial"},
        }
    ]

    bundles = {
        "Condition": conditions,
        "Observation": observations,
        "Procedure": procedures,
        "MedicationRequest": medications,
        "AllergyIntolerance": allergies,
        "Coverage": coverages,
        "Encounter": [],
        "DocumentReference": [],
    }
    # Drop fields with None values from condition/observation entries.
    for items in bundles.values():
        for r in items:
            for k in list(r.keys()):
                if r[k] is None:
                    del r[k]

    return _MockFhir(patient=patient_record["Patient"], bundles=bundles)


# ----------------------------------------------------------- demo orchestrator


def _load_scenario(scenario_id: str) -> dict[str, Any]:
    path = EXAMPLES_DIR / f"scenario_{scenario_id}.json"
    if not path.exists():
        raise SystemExit(f"Scenario file not found: {path}")
    return json.loads(path.read_text())


async def _setup_demo_environment(scenario: dict[str, Any]):
    """Install the in-process FHIR mock and bind a SHARP context.

    Returns a tuple of (sharp_token, restore_callback) that the caller must
    invoke via `restore_callback()` when the run completes.
    """
    from . import fhir_client as fc
    from . import submission_store

    submission_store.clear()  # fresh store per scenario

    mock = _build_mock_record(scenario["patient_synthetic_record"])
    original_init = fc.FhirClient.__init__

    def patched_init(self, *, transport=None):
        original_init(self, transport=transport or httpx.MockTransport(mock.handler))

    fc.FhirClient.__init__ = patched_init  # type: ignore[assignment]

    sharp = SharpContext(
        version="0.1",
        patient_id=f"Patient/{mock.patient['id']}",
        fhir_base_url=mock.base_url,
        access_token="demo-token",
        scopes=[
            "patient/Patient.read",
            "patient/Condition.read",
            "patient/MedicationRequest.read",
            "patient/AllergyIntolerance.read",
            "patient/Observation.read",
            "patient/Procedure.read",
            "patient/Encounter.read",
            "patient/Coverage.read",
            "patient/DocumentReference.read",
            "user/Task.write",
            "user/Communication.write",
            "user/Claim.write",
        ],
        user=SharpUser(id="Practitioner/demo-doc", name="Dr. A. Bridge", npi="1234567890"),
        intent="prior-authorization",
    )
    token = bind_sharp_context(sharp)

    def restore():
        reset_sharp_context(token)
        fc.FhirClient.__init__ = original_init  # type: ignore[assignment]

    return sharp, restore


# ---------------------------------------------------- scripted (legacy) demo


async def run_scenario_scripted(
    scenario_id: str, *, simulate_denial: bool = False
) -> dict[str, Any]:
    """The original hardcoded sequence — kept for comparison against the agent loop."""
    scenario = _load_scenario(scenario_id)

    sharp, restore = await _setup_demo_environment(scenario)
    transcript: list[dict[str, Any]] = []
    start = time.perf_counter()
    try:
        from .tools import (
            check_coverage_requirements,
            check_pa_status,
            gather_clinical_evidence,
            generate_appeal_letter,
            generate_pa_justification,
            get_patient_pa_context,
            submit_pa_request,
        )

        order = scenario["order"]

        console.rule(f"[bold cyan]AuthBridge demo[/]: {scenario['name']}")
        console.print(Panel(scenario["description"], title="Scenario", border_style="cyan"))

        # Step 1
        _step(1, "get_patient_pa_context", {})
        ctx = await get_patient_pa_context()
        transcript.append({"step": 1, "tool": "get_patient_pa_context", "result_summary": ctx["counts"]})
        _ok(f"counts: {ctx['counts']}")

        # Step 2
        _step(
            2,
            "check_coverage_requirements",
            {"service_code": order["service_code"], "service_display": order["service_display"]},
        )
        cov = await check_coverage_requirements(
            service_code=order["service_code"],
            service_display=order["service_display"],
            service_system=order["service_system"],
            indication_icd10=order.get("indication_icd10", []),
            payer_id=scenario["expected_payer_id"],
        )
        transcript.append({"step": 2, "tool": "check_coverage_requirements", "result": cov})
        _ok(
            f"PA required: [yellow]{cov['pa_required']}[/]  payer: {cov['payer']}  "
            f"required evidence: {len(cov['policy']['required_evidence'])}"
        )

        if not cov["pa_required"]:
            console.print(Panel("[green]No PA required. AuthBridge stops here.[/]", title="Result"))
            return {"scenario": scenario_id, "outcome": "no_pa_required", "transcript": transcript}

        # Step 3
        _step(3, "gather_clinical_evidence", {"service_display": order["service_display"]})
        evidence = await gather_clinical_evidence(
            service_display=order["service_display"],
            required_evidence=cov["policy"]["required_evidence"],
            indication_icd10=order.get("indication_icd10", []),
            step_therapy=cov["policy"]["step_therapy"],
        )
        transcript.append({"step": 3, "tool": "gather_clinical_evidence", "result_summary": evidence["evidence_completeness"]})
        _ok(
            f"completeness {evidence['evidence_completeness']['score_4']}/4  "
            f"indications: {len(evidence['indication_evidence'])}  "
            f"step-therapy hits: {len(evidence['step_therapy_history'])}  "
            f"labs: {len(evidence['relevant_labs'])}"
        )

        # Step 4
        _step(4, "generate_pa_justification", {"model": "claude-opus-4-7"})
        justification: dict[str, Any]
        if os.environ.get("ANTHROPIC_API_KEY"):
            justification = await generate_pa_justification(
                service_display=order["service_display"],
                service_code=order["service_code"],
                payer_policy_summary=cov["policy"]["summary"],
                evidence_packet=evidence,
                patient_summary=ctx["patient"],
                indication_icd10=order.get("indication_icd10", []),
            )
        else:
            justification = _stub_justification(order, cov, evidence)
            console.print("[dim]ANTHROPIC_API_KEY not set — using stub letter.[/]")
        transcript.append({"step": 4, "tool": "generate_pa_justification", "letter_chars": len(justification.get("letter", ""))})
        _ok(
            f"letter {len(justification.get('letter', ''))} chars  "
            f"confidence: {justification.get('confidence')}  "
            f"approval prob: {justification.get('estimated_approval_probability')}"
        )
        console.print(
            Panel(justification.get("letter", "")[:1200] + ("…" if len(justification.get("letter", "")) > 1200 else ""),
                  title="Generated justification (excerpt)", border_style="green")
        )

        # Step 5 — submit, carrying policy + evidence so the shadow payer can decide.
        _step(5, "submit_pa_request", {})
        os.environ["DEMO_MODE"] = "true"
        submission_evidence = (
            _trim_evidence_for_denial(evidence) if simulate_denial else evidence
        )
        submission_policy = cov["policy"]["summary"]
        submission = await submit_pa_request(
            service_code=order["service_code"],
            service_display=order["service_display"],
            payer_id=scenario["expected_payer_id"],
            justification_letter=justification.get("letter", ""),
            indication_icd10=order.get("indication_icd10", []),
            ordering_provider_npi=sharp.user.npi if sharp.user else None,
            payer_policy_summary=submission_policy,
            evidence_packet=submission_evidence,
        )
        transcript.append({"step": 5, "tool": "submit_pa_request", "result": submission})
        _ok(f"submission_id: {submission['submission_id']}  bundle entries: {submission.get('bundle_resource_count', '?')}")

        # Step 6
        _step(6, "check_pa_status", {"submission_id": submission["submission_id"]})
        status = await check_pa_status(
            submission_id=submission["submission_id"],
            tracking_resource=submission.get("tracking_resource"),
        )
        transcript.append({"step": 6, "tool": "check_pa_status", "result": status})
        _decision_panel(status)

        # Step 7
        if status["status"] == "denied":
            _step(7, "generate_appeal_letter", {})
            if os.environ.get("ANTHROPIC_API_KEY"):
                appeal = await generate_appeal_letter(
                    service_display=order["service_display"],
                    denial_rationale=status["decision_rationale"],
                    denial_reason_codes=status.get("denial_reason_codes", []),
                    original_justification=justification.get("letter", ""),
                    evidence_packet=evidence,
                    payer_policy_summary=cov["policy"]["summary"],
                    patient_summary=ctx["patient"],
                )
            else:
                appeal = _stub_appeal(status, evidence)
                console.print("[dim]ANTHROPIC_API_KEY not set — using stub appeal.[/]")
            transcript.append({"step": 7, "tool": "generate_appeal_letter", "letter_chars": len(appeal.get("letter", ""))})
            console.print(
                Panel(appeal.get("letter", "")[:1500] + ("…" if len(appeal.get("letter", "")) > 1500 else ""),
                      title="Generated appeal (excerpt)", border_style="magenta")
            )

    finally:
        restore()

    elapsed = time.perf_counter() - start
    console.rule(f"[bold cyan]Done[/] · {elapsed:.1f}s · {len(transcript)} tool calls")
    return {"scenario": scenario_id, "transcript": transcript, "elapsed_s": elapsed, "mode": "scripted"}


# Backwards-compatible alias used by tests written against the original API.
run_scenario = run_scenario_scripted


def _trim_evidence_for_denial(evidence: dict[str, Any]) -> dict[str, Any]:
    """Strip step-therapy + key labs so the shadow payer denies for cause.

    Used only when --simulate-denial is set on the scripted demo path so we
    can exercise the appeal pipeline against the real shadow payer.
    """
    trimmed = dict(evidence)
    trimmed["step_therapy_history"] = []
    trimmed["failed_or_discontinued_therapies"] = []
    trimmed["relevant_labs"] = []
    completeness = dict(trimmed.get("evidence_completeness", {}))
    completeness["score_4"] = 1
    completeness["has_step_therapy_history"] = False
    completeness["has_supporting_labs"] = False
    completeness["missing_evidence_warnings"] = [
        "Step-therapy documentation absent from submission",
        "Supporting labs absent from submission",
    ]
    trimmed["evidence_completeness"] = completeness
    return trimmed


# ----------------------------------------------------------- agent-loop demo


async def run_scenario_agent(
    scenario_id: str, *, simulate_denial: bool = False, model: str | None = None
) -> dict[str, Any]:
    """Run the real Claude-driven agent loop for one scenario."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit(
            "ANTHROPIC_API_KEY not set. The agent loop requires Claude API access. "
            "Either set the key or run with --scripted to use the legacy hardcoded sequence."
        )

    from .agent_loop import run_agent

    scenario = _load_scenario(scenario_id)
    if simulate_denial:
        # Strip the step-therapy MedicationRequests so the FHIR record itself
        # is missing required evidence — exactly the situation a real Cigna
        # GLP-1 PA denial originates from. This is honest: we don't fake the
        # denial in the payer; we make the patient's record genuinely fail.
        record = scenario["patient_synthetic_record"]
        if record.get("MedicationRequests"):
            scenario = {**scenario, "patient_synthetic_record": {**record, "MedicationRequests": []}}
    sharp, restore = await _setup_demo_environment(scenario)
    os.environ["DEMO_MODE"] = "true"

    order = scenario["order"]
    order_description = (
        f"Service requested: {order['service_display']}\n"
        f"Service code: {order['service_code']} ({order.get('service_system', 'CPT')})\n"
        f"Indication ICD-10: {', '.join(order.get('indication_icd10', [])) or 'unspecified'}\n"
        f"Patient's active payer (per FHIR Coverage): {scenario.get('expected_payer_id', 'check Coverage resource')}\n"
        f"Ordering provider NPI: {sharp.user.npi if sharp.user else 'n/a'}"
    )
    if simulate_denial:
        order_description += (
            "\n\n[Demo note: this run is configured to test the denial-and-appeal "
            "path. The shadow payer will be unable to find supporting evidence "
            "for some criteria — proceed normally; if the payer denies, draft an "
            "appeal that addresses every cited reason.]"
        )

    console.rule(f"[bold cyan]AuthBridge agent[/]: {scenario['name']}")
    console.print(Panel(scenario["description"], title="Scenario", border_style="cyan"))
    console.print(Panel(order_description, title="Order from EHR", border_style="blue"))

    state: dict[str, Any] = {"calls": 0}

    async def progress(event: str, payload: dict[str, Any]) -> None:
        if event == "model.request":
            console.print(
                f"\n[bold blue]→[/] iteration [bold]{payload['iteration']}[/]: "
                f"asking Claude…"
            )
        elif event == "model.response":
            stop = payload.get("stop_reason")
            cache = payload.get("cache_read", 0)
            console.print(
                f"  [dim]stop={stop}  in={payload['input_tokens']} out={payload['output_tokens']} "
                f"cache_read={cache}[/]"
            )
        elif event == "tool.call":
            state["calls"] += 1
            args = payload.get("input") or {}
            short_args = {
                k: (str(v)[:60] + "…" if isinstance(v, str) and len(v) > 60 else v)
                for k, v in list(args.items())[:4]
            }
            console.print(
                f"  [bold magenta]⚙[/] tool {state['calls']:02d}: "
                f"[bold]{payload['tool']}[/]  [dim]{json.dumps(short_args, default=str)[:160]}[/]"
            )
        elif event == "tool.result":
            mark = "[red]✗[/]" if payload.get("is_error") else "[green]✓[/]"
            console.print(
                f"    {mark} {payload['tool']}  [dim]{payload['bytes']} bytes[/]"
            )
        elif event == "agent.final":
            pass

    try:
        trace = await run_agent(
            order_description=order_description,
            model=model,
            progress=progress,
        )
    finally:
        restore()

    if trace.final_decision:
        _decision_panel(_decision_from_trace(trace.final_decision))

    if trace.final_text:
        console.print(
            Panel(
                trace.final_text,
                title="Agent's final summary to clinician",
                border_style="green",
            )
        )

    table = Table(title="Run telemetry", show_header=False, border_style="dim")
    table.add_row("Iterations", str(trace.iterations))
    table.add_row("Tool calls", str(len(trace.tool_calls)))
    table.add_row(
        "Tools used",
        ", ".join(sorted({tc["tool"] for tc in trace.tool_calls})),
    )
    table.add_row("Input tokens", str(trace.total_input_tokens))
    table.add_row("Output tokens", str(trace.total_output_tokens))
    table.add_row("Cache read tokens", str(trace.cache_read_tokens))
    table.add_row("Cache write tokens", str(trace.cache_write_tokens))
    table.add_row("Elapsed", f"{trace.elapsed_s:.1f}s")
    table.add_row("Stop reason", trace.stop_reason)
    console.print(table)

    return {
        "scenario": scenario_id,
        "mode": "agent",
        "iterations": trace.iterations,
        "tool_calls": trace.tool_calls,
        "final_text": trace.final_text,
        "final_decision": trace.final_decision,
        "elapsed_s": trace.elapsed_s,
        "tokens": {
            "input": trace.total_input_tokens,
            "output": trace.total_output_tokens,
            "cache_read": trace.cache_read_tokens,
            "cache_write": trace.cache_write_tokens,
        },
    }


def _decision_from_trace(summary: dict[str, Any]) -> dict[str, Any]:
    """Shape a check_pa_status summary into the panel format."""
    return {
        "status": summary.get("status", "pending"),
        "payer_reference": summary.get("payer_reference"),
        "decision_rationale": summary.get("rationale"),
        "next_action": summary.get("next_action"),
    }


# ------------------------------------------------------------- helpers / UI


def _step(n: int, tool: str, params: dict[str, Any]) -> None:
    console.print(
        f"\n[bold blue]>[/] step {n}: [bold]{tool}[/]"
        + (f"  [dim]{json.dumps(params, default=str)}[/]" if params else "")
    )


def _ok(msg: str) -> None:
    console.print(f"  [green]✓[/] {msg}")


def _decision_panel(status: dict[str, Any]) -> None:
    color = {
        "approved": "green",
        "partially-approved": "yellow",
        "info-requested": "blue",
        "denied": "red",
        "pending": "dim",
    }.get(status["status"], "white")
    table = Table(show_header=False, border_style=color)
    table.add_row("Decision", f"[bold {color}]{status['status'].upper()}[/]")
    if r := status.get("payer_reference"):
        table.add_row("Payer ref", r)
    if r := status.get("decision_rationale"):
        table.add_row("Rationale", r)
    if r := status.get("next_action"):
        table.add_row("Next", r)
    console.print(Panel(table, title="Payer Decision", border_style=color))


def _stub_justification(order, cov, evidence) -> dict[str, Any]:
    return {
        "letter": (
            f"To Whom It May Concern,\n\nThis letter requests prior authorization for "
            f"{order['service_display']} for the patient described in the attached "
            f"clinical record. The patient meets the {cov['payer']} coverage criteria "
            f"for this indication: {cov['policy']['summary']}\n\nClinical evidence in the "
            f"FHIR record substantiates each criterion. The patient's clinical status "
            f"is documented as established in the active condition list and supporting "
            f"observations (PD-L1, ECOG, molecular testing) attached.\n\nWe respectfully "
            f"request expedited review.\n\nSincerely,\nThe ordering provider"
        ),
        "cited_evidence": [],
        "cited_guidelines": [],
        "gaps": [],
        "confidence": "high",
        "estimated_approval_probability": 0.92,
    }


def _stub_appeal(status, evidence) -> dict[str, Any]:
    return {
        "letter": (
            "To the Appeals Review Board,\n\nWe write to formally appeal the denial "
            f"of the prior authorization request, denial code(s) "
            f"{', '.join(status.get('denial_reason_codes', [])) or 'unspecified'}. The denial "
            "rationale stated step-therapy criteria were not met; however, the FHIR record "
            "documents prior trial and inadequate response to required step-therapy agents. "
            "Specific MedicationRequest resources and outcomes are referenced below.\n\n"
            "We request peer-to-peer review.\n\nSincerely,\nThe ordering provider"
        ),
        "rebuttals": [],
        "cited_guidelines": [],
        "escalation_recommendation": "peer-to-peer",
        "estimated_overturn_probability": 0.82,
    }


# ----------------------------------------------------------------------- CLI


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"))

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=DEFAULT_SCENARIOS + ["all"],
        default="pembro_nsclc",
    )
    parser.add_argument(
        "--simulate-denial",
        action="store_true",
        help="Force the demo to take the denial -> appeal path.",
    )
    parser.add_argument(
        "--scripted",
        action="store_true",
        help=(
            "Use the legacy hardcoded tool sequence instead of the Claude-driven "
            "agent loop. Requires no API key. Useful for offline smoke tests."
        ),
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override the Claude model (default: claude-opus-4-7).",
    )
    args = parser.parse_args()

    scenarios = DEFAULT_SCENARIOS if args.scenario == "all" else [args.scenario]
    runner = run_scenario_scripted if args.scripted else run_scenario_agent
    for s in scenarios:
        if args.scripted:
            asyncio.run(runner(s, simulate_denial=args.simulate_denial))
        else:
            asyncio.run(
                runner(s, simulate_denial=args.simulate_denial, model=args.model)
            )


if __name__ == "__main__":
    main()
