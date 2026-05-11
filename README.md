# AuthBridge

**Autonomous Prior Authorization Intelligence Platform**

Built for the [Agents Assemble: The Healthcare AI Endgame](https://agents-assemble.devpost.com/) hackathon by Prompt Opinion / Darena Health.

> Right now, at 11pm, a physician is on hold with a payer trying to get approval for chemotherapy. Tomorrow, that drug gets delayed three days because the prior authorization paperwork cited the wrong diagnosis code. AuthBridge ends that story.

---

## Live deployment

| | |
|--|--|
| **🟢 Marketplace listing** | **[app.promptopinion.ai/marketplace/mcp/019e10ce-9b64-7665-a785-ed7d8e62e510](https://app.promptopinion.ai/marketplace/mcp/019e10ce-9b64-7665-a785-ed7d8e62e510)** ← install AuthBridge into any Prompt Opinion workspace in one click |
| **MCP server (production)** | https://authbridge-production-a639.up.railway.app |
| **Agent card** | https://authbridge-production-a639.up.railway.app/.well-known/agent-card.json |
| **MCP endpoint** | https://authbridge-production-a639.up.railway.app/mcp |
| **A2A endpoint** | https://authbridge-production-a639.up.railway.app/a2a |
| **Health** | https://authbridge-production-a639.up.railway.app/health |
| **Platform** | Deployed on Prompt Opinion ([app.promptopinion.ai](https://app.promptopinion.ai)) as MCP Server + BYO Agent **AuthBridge Reviewer** |
| **Hosting** | Railway (Nixpacks) · permanent, no cold starts |

---

## What it does (verified live)

AuthBridge is a **real Claude-driven multi-agent prior-authorization system** — not a scripted demo. Given a clinician's order, the agent autonomously decides which of seven tools to call, in what order, with what arguments, until it has either approved the request, drafted an appeal on denial, or flagged a documentation gap.

**Live runs verified across three specialties on the Prompt Opinion platform:**

| Specialty | Service | Indication | Outcome | Auth # |
|-----------|---------|------------|---------|--------|
| Oncology | Pembrolizumab 200mg IV q3wk (J9271) | Stage IV NSCLC (C34.91) | APPROVED | AUTH-C39B995E |
| Cardiology | Cardiac MRI w/ contrast (CPT 75561) | Suspected myocarditis (I40.9) | APPROVED | AUTH-50F02DC4 |
| Endocrinology | Semaglutide 1mg SC weekly | T2DM with hyperglycemia (E11.65) | APPROVED w/ step-therapy citation | AUTH-D061F943 |

**Safety property verified live:** when the wrong-patient context was bound to a semaglutide request, the agent stopped after `gather_clinical_evidence` and refused to fabricate step-therapy history — exactly what the system prompt's anti-fabrication rule mandates.

---

## Architecture

```mermaid
flowchart TB
    EHR[EHR / SMART on FHIR Launch] -->|patient_id + access_token| PO[Prompt Opinion Platform]
    PO -->|X-FHIR-Server-URL<br/>X-FHIR-Access-Token<br/>X-Patient-ID| AGENT[AuthBridge Reviewer A2A Agent]
    AGENT --> MCP[AuthBridge MCP Server<br/>7 tools]
    MCP --> FHIR[FHIR R4 Server]
    MCP --> CLAUDE[Claude Opus 4.7<br/>justification + shadow payer]
    MCP --> AUDIT[HIPAA Audit Log]
```

**Seven MCP tools, in execution order:**
1. `get_patient_pa_context` — pulls demographics, conditions, meds, labs, coverage from FHIR
2. `check_coverage_requirements` — Da Vinci CRD: PA required? what evidence?
3. `gather_clinical_evidence` — maps each policy requirement to FHIR resources
4. `generate_pa_justification` — Claude drafts the clinical narrative
5. `submit_pa_request` — builds Da Vinci PAS Bundle, POSTs to FHIR
6. `check_pa_status` — shadow payer (Claude) renders reasoned verdict
7. `generate_appeal_letter` — on denial, drafts the rebuttal

---

## Why this wins on judging criteria

| Criterion | AuthBridge |
|-----------|-----------|
| **AI Factor** | LLM-only feasible — payer policies are free-text PDFs, FHIR records are longitudinal, justification narratives need clinical voice. Rule engines have failed at this for 30 years. |
| **Potential Impact** | $1.3B/yr admin spend on PA · 13 hr/physician/week · 93% of physicians say PA delays care · 23% have had PA cause hospitalization (AMA 2024). |
| **Feasibility** | CMS-0057-F mandates FHIR PA infrastructure by Jan 1, 2027. We are the agent layer on top of legally-required pipes. HIPAA-aligned by design. |

---

## Standards implemented

- **FHIR R4** with US Core 6.1 profiles
- **SMART App Launch v2.0** (OAuth 2.0 + scope enforcement)
- **Da Vinci CRD / DTR / PAS** Implementation Guides
- **CDS Hooks 2.0** (order-select / order-sign)
- **SHARP-on-MCP** (per [docs.promptopinion.ai/fhir-context/mcp-fhir-context](https://docs.promptopinion.ai/fhir-context/mcp-fhir-context)) — patient + token + scopes propagated via X-FHIR-* HTTP headers
- **A2A Protocol v1.0** (agent card at /.well-known/agent-card.json; FHIR context in message.metadata)
- **Bulk FHIR Data Access** ($export) for population-level pre-auth screening

---

## Quick Start

```bash
# 1. Install
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Configure
cp .env.example .env
# edit .env: add ANTHROPIC_API_KEY=sk-ant-...

# 3. Run the real Claude-driven agent locally
python -m authbridge.demo --scenario pembro_nsclc

# 4. Or run all three scenarios
python -m authbridge.demo --scenario all

# 5. Force the denial → appeal path
python -m authbridge.demo --scenario semaglutide_t2dm --simulate-denial

# 6. Run the MCP server in HTTP mode
python -m authbridge.server --transport sse --port 8080

# 7. Use the legacy hardcoded sequence (no API key needed) for offline tests
python -m authbridge.demo --scenario pembro_nsclc --scripted
```

---

## Project layout

```
authbridge/
├── README.md                     ← you are here
├── SUBMISSION.md                 ← Devpost submission text
├── Procfile                      ← Railway: web: python -m authbridge.server
├── railway.toml                  ← Railway deploy config
├── requirements.txt
├── pyproject.toml
├── src/authbridge/
│   ├── server.py                 ← MCP + A2A HTTP transport (FastAPI)
│   ├── agent_loop.py             ← Claude tool-use orchestrator
│   ├── shadow_payer.py           ← Claude-based payer reviewer
│   ├── submission_store.py       ← in-memory PA submission state
│   ├── sharp_context.py          ← SHARP-on-MCP HTTP-header context
│   ├── fhir_client.py            ← FHIR R4 client
│   ├── claude_client.py          ← Anthropic wrapper w/ prompt caching
│   ├── policy_store.py           ← payer coverage rules
│   ├── audit.py                  ← HIPAA audit log
│   ├── demo.py                   ← end-to-end demo runner
│   └── tools/                    ← the 7 PA tools
├── agent/
│   ├── agent_card.json           ← A2A v1 agent card
│   └── agent_prompt.md           ← agent system prompt
├── data/
│   ├── examples/                 ← scenario JSONs
│   ├── fhir_bundles/             ← uploadable FHIR Bundles
│   ├── clinical_notes/           ← uploadable clinical notes (SOAP)
│   └── payer_policies/           ← sample payer criteria
├── demo/
│   ├── ui/                       ← single-file workflow visualization
│   ├── screenshots/              ← captured platform screenshots
│   ├── demo_video_script.md
│   └── DEMO_RECORDING_NOTES.md
├── docs/
│   ├── ARCHITECTURE.md
│   ├── DEMO_SCENARIOS.md
│   ├── IMPACT_METRICS.md
│   ├── HIPAA_COMPLIANCE.md
│   ├── DEPLOY_TO_PROMPT_OPINION.md
│   └── SEPSISGUARD_BUILD_SPEC.md   ← spec for the companion sepsis project
├── scripts/
│   ├── scenarios_to_fhir_bundles.py
│   └── make_logo.py
├── assets/authbridge_logo.png
└── tests/test_tools.py
```

---

## Deployment

See [`docs/DEPLOY_TO_PROMPT_OPINION.md`](docs/DEPLOY_TO_PROMPT_OPINION.md) for a step-by-step guide covering ngrok, Railway, and the Prompt Opinion platform integration.

**Currently deployed on Railway:** Nixpacks builder, Python 3.12, no cold starts, `/health` endpoint for healthcheck. Environment variables: `ANTHROPIC_API_KEY`, `PYTHONPATH=src`, `LOG_LEVEL=INFO`, `DEMO_MODE=true`.

---

## License

Apache 2.0 — see [LICENSE](LICENSE).

---

**Built by:** Kaustubh Pardeshi · for Agents Assemble 2026 · Prompt Opinion / Darena Health
