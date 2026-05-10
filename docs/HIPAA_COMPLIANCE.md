# AuthBridge — HIPAA Compliance Notes

This document explains how AuthBridge satisfies the HIPAA Security Rule
technical safeguards (45 CFR §164.312) and aligns with the ASTP/ONC §170.315
certification criteria. It is written for a Security Officer reviewing
whether AuthBridge can be deployed under their existing BAA.

## Architectural posture

**No PHI at rest in AuthBridge itself.** Every PHI access is read-through:
the FHIR client fetches, the Claude client reasons, and the response is
returned to the calling A2A agent. AuthBridge does not maintain a database
of patient records, a vector store of clinical text, or a cache of FHIR
responses. The audit log persists references (resource type + ID + trace
ID), never PHI content.

This means:
- **No BAA expansion needed for storage.** AuthBridge is a processor in the
  pure HIPAA sense.
- **No data-residency concerns.** PHI travels FHIR ↔ AuthBridge ↔ Claude;
  the org's existing BAA with the EHR and the Anthropic BAA cover it.
- **No data-deletion workflow needed.** There's nothing to delete.

## §164.312(a) — Access Control

| Standard | Implementation |
|----------|---------------|
| Unique user identification | The SHARP `user.id` (Practitioner FHIR ref) is captured on every audit record. |
| Emergency access | Out of scope at the agent level — handled by the EHR's break-the-glass workflow before the SHARP context is minted. |
| Automatic logoff | SHARP context tokens expire (`expires_at`) and the server rejects stale contexts. |
| Encryption and decryption | TLS 1.2+ enforced on all FHIR and payer calls; OAuth tokens never logged. |

## §164.312(b) — Audit Controls

The `authbridge.audit` module appends a JSON-Lines record for every
PHI-touching action:

```json
{"ts": 1715200000.0, "event": "fhir.request", "trace_id": "01HZX...K",
 "method": "GET", "url": "https://fhir.example/.../Patient/abc",
 "status": 200, "user": "Practitioner/dr-smith"}
```

Records contain:
- Timestamp (Unix epoch).
- Event name (e.g. `tool.get_patient_pa_context`, `fhir.request`).
- SHARP `trace_id` for cross-call correlation.
- SMART user identity (Practitioner reference + NPI when present).
- Resource references (NEVER resource content).

Records do **not** contain:
- Patient name, MRN, DOB, address, phone, or any other identifier.
- Clinical content (no condition text, no medication names, no labs).
- OAuth tokens, API keys, or other secrets.

The log is `JSON-Lines`, BAA-portable, and drop-in to any SIEM (Splunk,
Datadog, Sumo Logic, Snowflake) that ingests JSON.

## §164.312(c) — Integrity

- All FHIR writes are tracked by trace ID.
- Submitted Da Vinci PAS Bundles are stored in the audit log as content
  references, not content bodies.
- The MCP server is stateless; integrity is anchored in the EHR (FHIR
  server) and the audit log.

## §164.312(d) — Person or Entity Authentication

AuthBridge does not authenticate users itself. It trusts the SMART-on-FHIR
launch context the platform supplies. This is the correct boundary: the EHR
authenticates the clinician; the platform mints the SHARP context;
AuthBridge enforces the scopes the launch granted.

The `SharpContext.has_scope()` method implements the SMART App Launch v2
wildcard semantics (`patient/*.read` → `patient/Condition.read`) so per-tool
scope enforcement is correct.

## §164.312(e) — Transmission Security

- TLS 1.2+ on all outbound FHIR and payer calls.
- TLS 1.2+ on the MCP HTTP+SSE transport (terminate at the platform's load
  balancer in production).
- OAuth bearer tokens passed in `Authorization` headers, never query
  strings, never logged.

## Minimum necessary

The agent declares its required SMART scopes in `agent/agent_card.json` →
`context_propagation.required_scopes`. The MCP server enforces them per
tool via `require_scope()`. A tool that needs `Coverage` cannot opportunistically
read `MedicationRequest` — it would fail with `SharpScopeDenied`. This is
the technical implementation of the HIPAA "minimum necessary" principle.

## ASTP/ONC §170.315 alignment

| Criterion | AuthBridge support |
|-----------|------------------|
| §170.315(g)(10) — Standardized API for patient and population services | We consume the certified API; we do not reimplement it. SMART App Launch v2 + US Core 6.1 + Bulk Data Access. |
| §170.315(d)(2) — Auditable events and tamper-resistance | JSON-Lines audit log. |
| §170.315(d)(7) — End-user device encryption | Out of scope — AuthBridge is server-side. |

## What we do not claim

- AuthBridge is **not a substitute for HIPAA Privacy Rule policies** at the
  using organization (Notice of Privacy Practices, patient consent, etc.).
- AuthBridge is **not a HIPAA Business Associate by itself** — the using
  organization signs a BAA with the platform (Prompt Opinion / Darena
  Health) and with Anthropic; AuthBridge runs under those BAAs.
- AuthBridge **does not make medical decisions**. Every clinical
  justification and every appeal is presented for clinician sign-off
  before submission to the payer. The agent is autonomous in *drafting*,
  not in *deciding*.
