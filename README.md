# AuthBridge

**Autonomous Prior Authorization Intelligence Platform**

Built for the [Agents Assemble: The Healthcare AI Endgame](https://agents-assemble.devpost.com/) hackathon by Prompt Opinion / Darena Health.

> Right now, at 11pm, a physician is on hold with a payer trying to get approval for chemotherapy. Tomorrow, that drug gets delayed three days because the prior authorization paperwork cited the wrong diagnosis code. AuthBridge ends that story.

---

## What It Is

AuthBridge is a **real multi-agent prior authorization system**, not a hardcoded script. It pairs a SHARP-on-MCP server (the **Superpower**, exposing 7 FHIR/PA tools) with a Claude-driven A2A agent (the **Superhero**) that, given an EHR launch context, **autonomously decides** which tools to call, in what order, with what arguments — until it has either an approval, a denial with appeal drafted, or an info-request response.

The orchestration is **not pre-programmed**. The agent uses Anthropic's tool-use API (`claude-opus-4-7`) to plan and execute. In our verification runs, Claude:

- ran independent tools in parallel on iteration 1 (it figured out independence on its own),
- re-ran `gather_clinical_evidence` autonomously when the payer responded with `info-requested`,
- and **refused to fabricate step-therapy evidence or auto-resubmit** when the FHIR record genuinely lacked it — surfacing the gap to the clinician instead.

The "payer" in demo mode is also a Claude call (the **shadow payer**) that reads the actual policy and the submitted evidence packet and renders a reasoned verdict. There is no hash-based mock — when the case is strong, the shadow payer approves it; when it's weak, it denies or requests more info, with rationale.

It is built directly on the standards the CMS-0057-F Final Rule mandates by **January 1, 2027**:

- **Da Vinci CRD** (Coverage Requirements Discovery) — does this order need PA?
- **Da Vinci DTR** (Documentation Templates and Rules) — what evidence is required?
- **Da Vinci PAS** (Prior Authorization Support) — submit and track the request.
- **SHARP-on-MCP** — propagate the SMART-on-FHIR context to every downstream agent.

## Why It Wins

| Criterion | AuthBridge |
|-----------|-----------|
| **AI Factor** | LLM-only feasible: requires reading payer criteria PDFs, reasoning over a longitudinal FHIR record, and drafting clinical narrative. Rule engines have failed at this for 30 years. |
| **Potential Impact** | $1.3B/yr admin spend on PA · 13 hr/physician/week · 93% of physicians say PA delays care · 23% have had PA cause hospitalization · 8% have had PA cause permanent harm or death (AMA 2024). |
| **Feasibility** | CMS-0057-F mandates exactly this FHIR PA API by Jan 1, 2027. We are building the agent layer on top of legally-required infrastructure. HIPAA-compliant by design (no PHI at rest, OAuth scoped, audit-logged). |

## Architecture

```
EHR (SMART on FHIR launch)
     │  patient_id + access_token
     ▼
Prompt Opinion Platform
     │  SHARP context
     ▼
┌──────────────────────────────────────────────────────────┐
│ AuthBridge A2A Agent  (orchestrator)                     │
│   ├─ Clinical Context Sub-task                           │
│   ├─ Coverage Requirements Sub-task                      │
│   ├─ Justification Drafting Sub-task                     │
│   ├─ Submission Sub-task                                 │
│   └─ Status / Appeal Sub-task                            │
│                                                          │
│   uses ↓                                                 │
│                                                          │
│ AuthBridge MCP Server  (7 tools)                         │
│   1. get_patient_pa_context                              │
│   2. check_coverage_requirements                         │
│   3. gather_clinical_evidence                            │
│   4. generate_pa_justification                           │
│   5. submit_pa_request                                   │
│   6. check_pa_status                                     │
│   7. generate_appeal_letter                              │
└──────────────────────────────────────────────────────────┘
     │
     ▼
FHIR R4 server  (HAPI test / Epic / Cerner / Oracle Health)
```

## Quick Start

```bash
# 1. Install
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Configure
cp .env.example .env
# edit .env to add ANTHROPIC_API_KEY and FHIR_BASE_URL

# 3. Run the real Claude-driven agent against a demo scenario
python -m authbridge.demo --scenario pembro_nsclc

# 4. Or run all three scenarios
python -m authbridge.demo --scenario all

# 5. Force the denial → appeal path
python -m authbridge.demo --scenario semaglutide_t2dm --simulate-denial

# 6. Use the legacy hardcoded sequence (no API key needed) for offline tests
python -m authbridge.demo --scenario pembro_nsclc --scripted

# 7. Run the MCP server (stdio for local dev, sse for Prompt Opinion deployment)
python -m authbridge.server                                 # stdio (default)
python -m authbridge.server --transport sse --port 8080     # http+sse
```

The MCP server exposes:
- `tools/list` — the 7-tool catalog
- `tools/call` — invoke a single tool
- `agent/run` — invoke the full Claude-driven agent loop for one PA order

## Demo Scenarios

Three pre-built scenarios live in `data/examples/`:

1. **Pembrolizumab for NSCLC** — high-cost oncology PA, the canonical pain case.
2. **Cardiac MRI for suspected myocarditis** — imaging PA, requires guideline citation.
3. **Semaglutide (Ozempic) for type 2 diabetes** — GLP-1 PA with strict step-therapy criteria.

Each demonstrates a different PA pattern (medical necessity, imaging guidelines, step therapy) so judges can see breadth.

## Project Layout

```
authbridge/
├── README.md                 ← you are here
├── SUBMISSION.md             ← Devpost submission text
├── requirements.txt
├── pyproject.toml
├── .env.example
├── src/authbridge/
│   ├── server.py             ← MCP server entry point (stdio + http+sse)
│   ├── agent_loop.py         ← Claude-driven tool-use agent loop
│   ├── shadow_payer.py       ← Claude-based payer reviewer (demo mode)
│   ├── submission_store.py   ← in-memory PA submission state
│   ├── sharp_context.py      ← SHARP-on-MCP context propagation
│   ├── fhir_client.py        ← FHIR R4 client
│   ├── claude_client.py      ← Anthropic API wrapper w/ prompt caching
│   ├── policy_store.py       ← payer coverage rules
│   ├── audit.py              ← HIPAA audit log
│   ├── demo.py               ← demo runner (--agent default, --scripted available)
│   └── tools/                ← the 7 PA tools
├── agent/
│   ├── agent_card.json       ← A2A agent card for Prompt Opinion
│   └── agent_prompt.md       ← agent system prompt
├── data/
│   ├── examples/             ← demo PA scenarios
│   ├── payer_policies/       ← sample payer criteria
│   └── synthea/              ← synthetic patient bundles
├── demo/
│   ├── ui/                   ← demo web UI
│   └── workflow_diagram.md
├── docs/
│   ├── ARCHITECTURE.md
│   ├── DEMO_SCENARIOS.md
│   ├── IMPACT_METRICS.md
│   └── HIPAA_COMPLIANCE.md
└── tests/
```

## Standards Implemented

- **FHIR R4** with US Core 6.1 profiles
- **SMART App Launch v2.0** (OAuth 2.0 + PKCE + token introspection)
- **Da Vinci CRD / DTR / PAS** Implementation Guides
- **CDS Hooks** (`order-select` and `order-sign` hooks fire AuthBridge in real time)
- **SHARP-on-MCP** for context propagation across A2A call chains
- **Bulk FHIR Data Access** ($export) for population-level pre-auth screening

## License

Apache 2.0 — see LICENSE.

---

**Built by:** Kaustubh Pardeshi · for Agents Assemble 2026
