# AuthBridge — Architecture

## One-page system diagram

```
                        ┌───────────────────────────────┐
                        │  EHR (Epic / Cerner / Athena) │
                        │   SMART on FHIR launch        │
                        └──────────────┬────────────────┘
                                       │ patient_id + access_token + scopes
                                       ▼
                  ┌──────────────────────────────────────────┐
                  │          Prompt Opinion Platform         │
                  │  - 5T deliverables router                │
                  │  - A2A wire format                       │
                  │  - SHARP context bridge                  │
                  └──────────────┬───────────────────────────┘
                                 │  _meta.sharp envelope
                                 ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                AuthBridge A2A Agent (orchestrator)           │
   │                                                              │
   │   skill: prior_authorization_intake                          │
   │   ├─ step 1  get_patient_pa_context                          │
   │   ├─ step 2  check_coverage_requirements   (Da Vinci CRD)    │
   │   ├─ step 3  gather_clinical_evidence      (Da Vinci DTR)    │
   │   ├─ step 4  generate_pa_justification     (Claude Opus 4.7) │
   │   ├─ step 5  submit_pa_request             (Da Vinci PAS)    │
   │   ├─ step 6  check_pa_status               (ClaimResponse)   │
   │   └─ step 7  generate_appeal_letter        (Claude Opus 4.7) │
   │                                                              │
   │   reads tools from ↓                                         │
   └──────────────────────────────┬───────────────────────────────┘
                                  ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                AuthBridge MCP server (this repo)             │
   │  src/authbridge/server.py                                    │
   │   ├─ stdio transport      (local IDE integration)            │
   │   └─ http+sse transport   (Prompt Opinion deployment)        │
   │                                                              │
   │  src/authbridge/sharp_context.py                             │
   │   - SharpContext (contextvar)                                │
   │   - SMART scope check                                        │
   │   - token expiry check                                       │
   │                                                              │
   │  src/authbridge/fhir_client.py                               │
   │   - async R4 client                                          │
   │   - reads OAuth token from SHARP context                     │
   │   - bulk patient_record() fan-out                            │
   │                                                              │
   │  src/authbridge/claude_client.py                             │
   │   - prompt-cached blocks (system, payer policy, guidelines)  │
   │   - structured JSON output                                   │
   │                                                              │
   │  src/authbridge/audit.py                                     │
   │   - HIPAA-aligned JSONL audit log                            │
   │   - never logs PHI; only references                          │
   └──────────────────────────────┬───────────────────────────────┘
                                  ▼
                  ┌──────────────────────────────┐
                  │  FHIR R4 server              │
                  │   HAPI test / Epic / Cerner  │
                  │   / Oracle Health / MeldRx   │
                  └──────────────────────────────┘
                                  │
                                  ▼
                  ┌──────────────────────────────┐
                  │  Payer Da Vinci PAS endpoint │
                  │   (Aetna, UHC, Cigna, …)     │
                  └──────────────────────────────┘
```

## Request lifecycle (one PA, end-to-end)

```
t=0.0s   EHR POSTs CDS Hook 'order-sign' to Prompt Opinion.
t=0.1s   Platform mints SHARP context from the SMART launch token.
t=0.2s   Platform invokes A2A skill 'prior_authorization_intake'.

t=0.3s   AuthBridge agent calls MCP tool 1 (get_patient_pa_context).
t=1.1s   8 parallel FHIR searches return; ~120 resources reduced to ~60-line summary.

t=1.2s   AuthBridge calls tool 2 (check_coverage_requirements).
t=1.4s   PolicyStore (or live CRD) returns policy + required_evidence list.

t=1.5s   AuthBridge calls tool 3 (gather_clinical_evidence).
t=2.3s   FHIR searches map each evidence requirement to FHIR resources.

t=2.4s   AuthBridge calls tool 4 (generate_pa_justification).
t=14.0s  Claude Opus 4.7 returns structured letter (~400 words) + citations.
         Cache hit ratio 0.83 on system+policy blocks → ~$0.04/request.

t=14.1s  AuthBridge calls tool 5 (submit_pa_request).
t=14.6s  Da Vinci PAS Bundle posted; tracking Task created.

t=14.7s  AuthBridge calls tool 6 (check_pa_status). Demo: deterministic decision.
         Production: long-running A2A task polls every 5 min until terminal state.

t=14.8s  Decision returned to platform; 5T outputs surfaced:
           Talk      → terse status to physician
           Template  → signed PA letter
           Table     → tracker row in PA dashboard
           Transaction → PAS Bundle in audit log
           Task      → follow-up Task (book infusion / appeal review / etc)
```

## Component boundaries and why

| Layer | Responsibility | Why a separate layer |
|-------|----------------|---------------------|
| **EHR + Platform** | SMART launch, OAuth, SHARP context mint | These are the org's regulated systems — AuthBridge never replicates them |
| **A2A agent** | Orchestration, decision rules, conversation | Scope changes and escalation policies belong in declarative agent config, not buried in tool code |
| **MCP server** | Stateless tool execution + scope enforcement | One MCP server can be reused by many agents; tools are the unit of reuse |
| **FHIR client** | All FHIR I/O, retry, audit | One place to enforce US Core profile checks and SMART scopes |
| **Claude client** | All LLM I/O + prompt caching | Cache discipline matters for hospital-scale economics |
| **Audit log** | HIPAA §164.312(b) audit controls | Independent of business logic so it survives every refactor |

## SHARP context propagation (the core technical bet)

Every MCP tool call from the platform carries:

```json
{
  "method": "tools/call",
  "params": {
    "name": "get_patient_pa_context",
    "arguments": {},
    "_meta": {
      "sharp": {
        "version": "0.1",
        "patient_id": "Patient/example-123",
        "fhir_base_url": "https://fhir.epic.com/.../api/FHIR/R4",
        "access_token": "<JWT>",
        "scopes": ["patient/*.read", "user/Coverage.read"],
        "user": { "id": "Practitioner/dr-smith", "npi": "1234567890" },
        "intent": "prior-authorization",
        "trace_id": "01HZX...K"
      }
    }
  }
}
```

`server.py` parses the envelope, constructs a `SharpContext`, and binds it to a `contextvars.ContextVar` for the duration of the tool call. Every downstream component — `FhirClient`, `ClaudeClient`, `audit_log` — reads the bound context. **No tool function takes `patient_id` as an argument.** This is the win: orchestration logic doesn't have to thread credentials through, and a single misuse can't leak a patient ID across requests.

## Where the LLM is and isn't

LLM calls happen only in **tools 4 and 7** (justification + appeal). Everything else is deterministic FHIR + policy lookups. The LLM sees only:

- The cacheable system prompt (general clinical writing instructions).
- The payer policy text (cacheable per payer + procedure).
- An optional clinical guideline excerpt (cacheable per condition).
- The structured evidence packet (varies per request — uncached).
- The patient demographics (gender + birth year only — never name/MRN).

The LLM never sees raw FHIR JSON, full clinical notes, or any free-text PHI. The evidence packet is structured and pre-de-identified by the patient context tool.

## Why this scales to a hospital

A 300-bed hospital sees ~200 PAs/day. With AuthBridge:

- Day 1, payer A's policy text is cached → first 5 PAs cost $0.30 each, next 195 cost $0.04 each.
- Per-day Claude cost ≈ $9. Per-physician savings ≈ $700 (3 hours × $230/hr loaded).
- ROI ≈ 75x at the FTE level, before counting prevented denials and prevented hospitalizations.
