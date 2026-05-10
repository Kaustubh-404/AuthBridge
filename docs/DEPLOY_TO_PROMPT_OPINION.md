# Deploying AuthBridge to app.promptopinion.ai

End-to-end walkthrough: from a fresh Prompt Opinion account to AuthBridge
running as both an MCP server and an A2A agent inside the platform.

---

## What you'll wire up

```
app.promptopinion.ai
  ├─ Configuration → MCP Servers      ← AuthBridge MCP (7 tools)
  ├─ Agents → External Agents         ← AuthBridge A2A (the Claude-driven loop)
  └─ Agents → BYO Agents              ← "AuthBridge Reviewer" (uses our MCP + grounding)

       ↑ both connected via ngrok ↑
       ↓                          ↓

[Your laptop]
  └─ python -m authbridge.server --transport sse --port 8080
```

---

## Prerequisites

- Prompt Opinion account at `app.promptopinion.ai` (free tier with Gemini works)
- A model configured in **Configuration → Models** (default Gemini is fine)
- General Chat Agent enabled (**Agents → Po Agents** → toggle Active)
- At least one patient in the workspace (**Patient Data → Import**)
- Anthropic API key in `.env` (`ANTHROPIC_API_KEY=sk-ant-...`)

---

## Step 1 — Install ngrok

ngrok exposes your local server on a public HTTPS URL the platform can call.

```bash
# macOS
brew install ngrok

# Debian / Ubuntu
curl -sSL https://ngrok-agent.s3.amazonaws.com/ngrok.asc | sudo tee /etc/apt/trusted.gpg.d/ngrok.asc >/dev/null
echo "deb https://ngrok-agent.s3.amazonaws.com buster main" | sudo tee /etc/apt/sources.list.d/ngrok.list
sudo apt update && sudo apt install ngrok

# Or download directly
# https://ngrok.com/download
```

Then sign up at <https://ngrok.com> (free tier is fine), grab your auth token
from the dashboard, and configure:

```bash
ngrok config add-authtoken <YOUR_NGROK_TOKEN>
```

---

## Step 2 — Start AuthBridge in HTTP mode

```bash
cd /downloads/devpost-agents-assemble
PYTHONPATH=src .venv/bin/python -m authbridge.server --transport sse --port 8080
```

You should see:

```
[authbridge] MCP server listening on http://0.0.0.0:8080
  POST /mcp                          — MCP tool calls (Configuration → MCP Servers)
  POST /a2a                          — A2A v1 messages (Agents → External Agents)
  GET  /.well-known/agent-card.json  — A2A v1 agent card
```

Leave this terminal running.

---

## Step 3 — Expose it with ngrok

In a **second terminal**:

```bash
ngrok http 8080
```

ngrok prints a forwarding URL like:

```
Forwarding   https://1a2b-3c4d.ngrok-free.app -> http://localhost:8080
```

Copy the `https://...ngrok-free.app` URL. **Don't close this terminal either.**

Verify both endpoints are reachable from the public internet:

```bash
# Should return the agent card
curl https://<your-ngrok-url>/.well-known/agent-card.json

# Should return tools/list
curl -X POST https://<your-ngrok-url>/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

---

## Step 4a — Register as an MCP server

This makes our 7 tools available to BYO agents on the platform.

1. In the workspace, navigate to **Configuration → MCP Servers**
2. Click **Add MCP Server** (or equivalent button)
3. Fill in:
   - **Name:** `AuthBridge MCP`
   - **URL:** `https://<your-ngrok-url>/mcp`
   - **Transport:** Streamable HTTP (or whichever the UI calls "POST /mcp")
   - **Pass FHIR token:** ✅ **Enable this** — this is the key checkbox the
     getting-started video calls out. Without it, our tools won't receive
     `X-FHIR-Server-URL` / `X-FHIR-Access-Token` / `X-Patient-ID` headers
     and every FHIR call from the agent will fail with "no SHARP context".
4. Click **Save** / **Connect**

The platform will perform an **`initialize`** handshake against
`POST /mcp`. Our server replies with the `ai.promptopinion/fhir-context`
extension declaring 12 SMART scopes (6 required, 6 optional). The platform
shows you the scope list and asks you to authorize. Click **Authorize**.

You should now see the 7 tools listed:

- `get_patient_pa_context`
- `check_coverage_requirements`
- `gather_clinical_evidence`
- `generate_pa_justification`
- `submit_pa_request`
- `check_pa_status`
- `generate_appeal_letter`

---

## Step 4b — Register as an A2A external agent

This makes the **full autonomous Claude-driven agent loop** discoverable
to the General Chat Agent (and any other BYO agent).

1. Navigate to **Agents → External Agents**
2. Click **Add Connection**
3. **URL:** `https://<your-ngrok-url>/.well-known/agent-card.json`
4. Click **Check** (the platform fetches the card and displays our skills)
5. **Name:** `AuthBridge Agent`
6. Toggle **FHIR context** on (it should auto-populate from the card,
   since our card declares `required: true` for the fhir-context extension)
7. Click **Save**

You'll see three skills in the platform:

- `prior_authorization_intake` — full PA workflow
- `appeal_denied_pa` — generate appeal on denial
- `pa_status_check` — poll status

---

## Step 5 — Build a BYO Agent that uses our MCP

This is the **Scenario 1 + Scenario 2 hybrid** — a no-code platform agent
grounded on payer policies, calling our MCP tools.

1. Navigate to **Configuration → Collections** → **Add Collection**
   - Name: `Payer Policies`
   - Upload all three policy files from `data/payer_policies/`:
     - `aetna_pembrolizumab_J9271.json`
     - `uhc_cardiac_mri_75561.json`
     - `cigna_semaglutide_ozempic.json`
2. Navigate to **Agents → BYO Agents** → **Add AI Agent**
3. Fill in:
   - **Name:** `AuthBridge Reviewer`
   - **Description:** "Validates a clinician's order against the patient's
     FHIR record and the relevant payer policy; submits a structured PA
     request via the AuthBridge MCP server."
   - **Scope:** Single Patient
   - **Grounding:** workspace collection → `Payer Policies`
   - **Tools (MCP):** select all 7 tools from `AuthBridge MCP`
   - **A2A:** ✅ Enable
   - **Skills:** add one with name `submit_prior_authorization` and
     description matching the agent_prompt.md
4. Click **Save**

---

## Step 6 — Test from the Launchpad

1. Click **Launchpad** (top right)
2. **Start new session**
3. Pick the patient **NSCLC Demo-Patient**
4. Pick agent **General Chat Agent**
5. Toggle **Tool call visibility** on (per the video)
6. In the chat box, type:

   > Run a prior authorization for pembrolizumab 200mg IV every 3 weeks for
   > stage IV NSCLC, ICD-10 C34.91. Aetna is the payer.

7. (Or, alternatively, ask the General Chat Agent to **consult with
   AuthBridge Reviewer** — that exercises the A2A path.)

You should watch the tools fire in sequence:

- `get_patient_pa_context` — fetches our uploaded NSCLC patient
- `check_coverage_requirements` — looks up Aetna J9271 policy
- `gather_clinical_evidence` — finds the PD-L1, EGFR, ALK, ECOG observations
- `generate_pa_justification` — Claude drafts the letter
- `submit_pa_request` — builds the Da Vinci PAS Bundle
- `check_pa_status` — shadow payer (Claude) renders the verdict
- (`generate_appeal_letter` if denied)

The General Chat Agent then reports the outcome to you.

---

## Step 7 — Publish to Marketplace Studio

When everything works:

1. Navigate to **Marketplace Studio → MCP Servers**
2. Click **Publish** for AuthBridge MCP
3. Navigate to **Marketplace Studio → Agents**
4. Click **Publish** for AuthBridge Agent (and the BYO Reviewer if you
   want both visible)

Per the hackathon rules, **publishing is required** before judging. The
detailed publishing video the hackathon mentions is shipping separately —
but the **Manage** sub-page should walk through the visibility settings.

---

## Troubleshooting

### "Could not connect" when registering the MCP server
- Make sure the ngrok URL ends with `/mcp` (not just the base URL)
- Verify ngrok is still running (`curl https://<url>/health` should return `{"status":"ok"}`)

### "Missing X-FHIR-Server-URL header"
- The **Pass FHIR token** checkbox in the MCP server config is unchecked.
  Re-edit the MCP server entry and toggle it on.

### "Method not supported: tools/run"
- The platform may use a different MCP method name. Check your handler in
  `server.py:handle_call` — you may need to add a synonym.

### Agent times out after ~60 seconds
- Each PA flow takes 60-90s (six Claude calls). The platform may set a
  shorter timeout. Solution: register as A2A external agent (which is
  long-running by spec) rather than as an MCP tool the agent has to wait on.

### Empty FHIR responses
- Confirm the patient was imported (Patient Data → List)
- Confirm `X-Patient-ID` is the workspace-assigned UUID (e.g.
  `33b3f760-6ff0-4fd8-bbdb-87cfd3b377a0`), not the literal `demo-pembro-nsclc`
  ID from our scenario file

---

## Production hardening (post-hackathon)

The deployment above is sufficient for the demo. For production:

- Replace ngrok with a real cloud deployment (Fly.io, Render, Railway —
  the server is a single Python process, no special infra)
- Add an HTTP `Authorization` header check on the `/mcp` and `/a2a`
  endpoints (the platform supports per-server API keys)
- Move the audit log from JSONL on disk to your SIEM
- Switch `DEMO_MODE=false` and integrate the live payer's PAS endpoint
  (replacing the shadow payer)
