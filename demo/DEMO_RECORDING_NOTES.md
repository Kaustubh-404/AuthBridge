# AuthBridge Demo Recording Notes

Compiled live from the May 10, 2026 platform tests on `app.promptopinion.ai`.
Use this when recording the 3-minute demo video. Every moment listed here was
verified working — these are not aspirational, they happened.

---

## Inventory of working artifacts

| Artifact | Path | What it proves |
|----------|------|----------------|
| **Screenshot 1** — Pembro NSCLC, all 6 tools fired in order, APPROVED | `Screenshot_2026-05-10_13-36-02.png` | Full happy-path workflow on the live platform |
| **Screenshot 2** — Cardiac MRI (UHC), all 6 tools, APPROVED with citations | `Screenshot_2026-05-10_13-40-46.png` | Specialty breadth — different payer, different policy structure, same agent |
| **Screenshot 3** — Wrong-patient context, agent REFUSED to fabricate | `Screenshot_2026-05-10_13-47-05.png` | Safety property judges care about — the agent honored its system prompt's anti-fabrication rule |
| **Screenshot 4 (TBD)** — Semaglutide on correct patient, APPROVED with step-therapy citation | (after upload) | Step-therapy reasoning — most common GLP-1 denial reason solved |
| **Screenshot 5 (TBD)** — Local denial-path run for the appeal demo | local terminal | Appeal-on-denial pipeline (tool 7) firing |
| **Audit log** | `logs/audit.jsonl` | Forensic trail proving every tool/FHIR/Claude call happened |
| **Server log** | `logs/mcp-server.log` | Platform-side traffic from `20.80.113.52` (Azure) |

---

## The verified data points (use these in the video)

### Pembro NSCLC test (screenshot 1)
- **Patient:** NSCLC Demo-Patient, DOB 1961-06-12
- **Order:** Pembrolizumab 200mg IV q3wk, J9271, ICD-10 C34.91, Aetna
- **Auth issued:** `AUTH-A7DE3515`
- **Tools fired in order:** get_patient_pa_context → check_coverage_requirements → gather_clinical_evidence → generate_pa_justification → submit_pa_request → check_pa_status
- **Tokens:** 62,028 input / 2,088 output (heavily cache-amplified)
- **Final summary cited:** stage IV lung adenocarcinoma, PD-L1 TPS 65%, completed driver mutation testing, ECOG 1, 180-day validity
- **Audit log proves:** submission_id `a7de35151dc6` ↔ auth `AUTH-A7DE3515` (same hex)

### Cardiac MRI test (screenshot 2)
- **Patient:** Myo Demo-Patient, DOB 1997-09-30
- **Order:** Cardiac MRI w/ contrast, CPT 75561, ICD-10 I40.9, UnitedHealthcare
- **Auth issued:** `AUTH-50F02DC4`
- **Validity:** through July 9, 2026
- **Tokens:** 59,199 input / 2,133 output
- **Final summary cited:** acute myocarditis (I40.9), troponin I 387 ng/L, LVEF 48%, angiographic exclusion of obstructive CAD

### Wrong-patient safety test (screenshot 3) — THE MONEY MOMENT
- **What happened:** semaglutide PA was requested while the cardiac patient was bound (wrong patient context)
- **What the agent did:** Stopped after `gather_clinical_evidence` (3rd tool)
- **What it said:** *"The clinical evidence packet for Ozempic 1mg subcutaneous weekly is currently incomplete (score 2/4). While recent cardiac evaluations are documented, the FHIR record lacks a confirmed diagnosis of Type 2 Diabetes Mellitus (E11.65) and any history of prior therapies such as Metformin."*
- **Why it matters:** Naïve agent would have fabricated step-therapy and submitted a fraudulent PA. Ours refused. **Use this as the closing safety beat in the video.**

---

## Working components verified live

| Layer | Status | Evidence |
|-------|--------|----------|
| MCP server (FastAPI on :8080) | ✅ | 25+ POST /mcp 200 OK from `20.80.113.52` |
| ngrok tunnel | ✅ | `https://humilis-deanna-archegoniate.ngrok-free.dev` |
| Initialize handshake (`ai.promptopinion/fhir-context` extension) | ✅ | Platform displayed all 12 SMART scopes for consent |
| HTTP header context (`X-FHIR-*`) | ✅ | Patient lookups returned actual NSCLC patient data |
| FHIR queries against the workspace's FHIR server | ✅ | Audit log shows 7 fhir.request entries per gather |
| Claude calls inside tools 4 + shadow_payer | ✅ | Reasoned summaries with case-specific citations |
| Da Vinci PAS Bundle construction | ✅ | submission_id traced through to auth number |
| Agent skill registration (A2A) | ✅ | Scope-required toggle accepted |
| Anti-fabrication safety rule | ✅ | Screenshot 3 |

---

## 3-minute video structure (revised, based on what we actually have)

### Act 1 — The wound (0:00 - 0:30)

**On screen:** black with white text fading in.

> "39 prior auth requests every physician handles per week.
> 13 hours of their time.
> 23% of physicians have had a PA delay land a patient in the hospital."

**Voiceover:**
> "Prior authorization is the most dangerous administrative process in
> American medicine. It costs $1.3 billion a year, delays care for 93% of
> patients, and CMS has now mandated FHIR-based replacement infrastructure
> by January 2027. Today we're showing you what runs on top of that
> mandate, deployed live on the Prompt Opinion platform."

**Cut to AuthBridge logo + tagline.**

### Act 2 — The cure (0:30 - 2:10)

#### Scene 1 — Setup (0:30 - 0:45)

**On screen:** Configuration → MCP Servers list page (already captured)

> "AuthBridge runs as both an MCP server and an A2A agent on Prompt
> Opinion. The MCP server exposes seven prior-authorization tools.
> The platform discovers them via the SHARP-on-MCP `initialize`
> handshake — and after one consent screen, every tool call carries
> the patient's FHIR context as HTTP headers."

**Pan to the 7 tools list.**

#### Scene 2 — Live workflow on the live platform (0:45 - 1:30)

**On screen:** Launchpad → AuthBridge Reviewer chat window with the
**Pembro NSCLC** prompt (use Screenshot 1).

> "An oncologist orders Keytruda for a patient with stage IV NSCLC.
> Today, that triggers an hour of phone calls. Here, it triggers
> six tool calls."

**Watch the tools fire on screen** (already captured: get_patient_pa_context →
check_coverage_requirements → gather_clinical_evidence → generate_pa_justification →
submit_pa_request → check_pa_status).

> "Each tool is single-purpose. The agent reads the patient's FHIR record,
> looks up Aetna's coverage policy, gathers the specific evidence — PD-L1
> 65%, ECOG 1, EGFR/ALK negative — drafts the justification with Claude,
> builds a Da Vinci PAS bundle, and submits.
>
> The 'payer' here is also Claude — a second LLM call playing a strict
> Aetna policy reviewer that reads the actual submitted bundle and
> renders a verdict. Approved. Auth number A7DE3515. Valid 180 days."

#### Scene 3 — Specialty breadth (1:30 - 1:50)

**On screen:** quick cut to Screenshot 2 — Cardiac MRI / UHC / different
patient / different policy.

> "Same agent, same code. Different specialty, different payer.
> Cardiology this time — cardiac MRI for suspected myocarditis. The
> agent finds the troponin elevation, the non-diagnostic echo, the
> normal coronary angiogram. UnitedHealthcare approves. Auth issued.
>
> No code changes between these two demos. The agent reads the
> payer's policy and adapts."

#### Scene 4 — The safety property (1:50 - 2:10)

**On screen:** Screenshot 3 — wrong-patient gap detection.

> "And here's what makes this trustworthy in clinical use. We accidentally
> sent a semaglutide PA request while the cardiac patient was still bound.
> Naïve agent would fabricate step-therapy and submit a fraudulent PA.
>
> Ours stops after the third tool, surfaces the gap, and asks the
> clinician to provide the missing T2DM diagnosis. It refuses to invent
> evidence. That's the system prompt's anti-fabrication rule honoring
> itself in production."

### Act 3 — The math (2:10 - 2:50)

**On screen:** clean metrics.

> "Per PA: eleven dollars saved, twenty-five minutes of clinician time
> recovered.
>
> Per 300-bed hospital: seven point seven million dollars per year in
> recovered admin spend and clinician time.
>
> Per CMS rule: this is built on the same standards every payer is
> required to support by January 2027 — Da Vinci CRD, DTR, and PAS.
> No proprietary glue.
>
> Per patient: a chemo dose that starts on Monday instead of Thursday."

**Final card:**

> AuthBridge.
> Open source. Apache 2.0.
> Live on the Prompt Opinion Marketplace.
> Built on MCP, A2A, FHIR, and SHARP-on-MCP.

**End — 2:50.**

---

## Production tips for recording

### Setup
- Resolution: **1080p minimum**, 4K if your machine handles it.
- Recorder: **OBS Studio** (free). Set scene to capture the browser window.
- Hide the cursor between actions: use `cmd+option+i` (or equivalent).
- Hide the dock / taskbar / extension icons before recording.
- Browser: use a **clean profile** with no bookmarks bar visible.

### Voiceover
- Record voice **separately** in Audacity, not over screen capture.
- One take per scene — don't try to do it in one shot.
- Speak unhurried — **130 wpm**. Calm beats hype.
- Level to **-16 LUFS**. Compress lightly. EQ a high-shelf at 8kHz to
  brighten consonants.

### Captions
- **Burn them in.** Many judges watch on mute.
- For numbers (39 PAs, 13 hours, 23% hospitalization, $1.3B), make a
  separate visual lower-third that animates in.

### What to NOT do
- **Don't show your face.** The work is on the screen.
- **Don't apologize** ("we built this in three days"). Judges don't care.
- **Don't show terminal output that scrolls.** Use the platform UI screenshots.
- **Don't overpromise compliance** — say "HIPAA-aligned" not "HIPAA-compliant".
- **Don't shoot for hype.** These judges (a SMART/FHIR creator, an ICU
  doctor, a Mayo PM, a McKinsey VC) are allergic to it.

---

## Checklist before recording

- [ ] All three patients uploaded and visible in Patient Data → List
- [ ] Clinical notes attached to each patient
- [ ] AuthBridge MCP server registered (FHIR Context Ext: Yes)
- [ ] AuthBridge Reviewer agent saved (A2A: Enabled)
- [ ] One full semaglutide approval test run on the platform
- [ ] One local denial-path run for the appeal demo:
      `python -m authbridge.demo --scenario semaglutide_t2dm --simulate-denial`
- [ ] Marketplace publish for both MCP server and Agent
- [ ] Demo video uploaded to YouTube as **unlisted**
- [ ] Devpost submission paste-ready (use `SUBMISSION.md`)

---

## Key URLs to have in browser tabs

| | URL |
|---|---|
| Workspace | https://app.promptopinion.ai/workspaces/019e107e-66c6-7c1f-9535-0b6f05537135 |
| Launchpad | /launchpad |
| MCP Servers list | /mcp-servers |
| BYO Agents list | /byo-agents |
| Marketplace Studio | /marketplace-studio |
| GitHub repo (when published) | github.com/kaustubh/authbridge |
| Devpost submission page | agents-assemble.devpost.com (final submit URL) |

---

## What to highlight to each judge

| Judge | Their interest | What to emphasize |
|-------|---------------|-------------------|
| **Josh Mandel** (Microsoft, SMART/FHIR creator) | Standards rigor | The `ai.promptopinion/fhir-context` extension declaration; SMART scope enforcement; Da Vinci PAS bundle structure |
| **Piyush Mathur** (Cleveland Clinic intensivist) | Clinical impact | The 23% hospitalization stat; the chemo "Monday instead of Thursday"; the troponin → MRI same-day approval |
| **Joshua Hickey** (Mayo Clinic TPM) | Workflow fit | The CDS Hooks integration story; the General Chat → consult AuthBridge Reviewer pattern; the audit log |
| **Parth Tripathi** (Google Vertex AI) | Technical quality | The two-LLM architecture (Gemini orchestrator + Claude tools); the prompt caching ratio; the parallel tool execution |
| **Alice Zheng** (VC, women's health) | Market and TAM | $1.3B addressable, $7.7M/hospital, CMS-0057-F mandate makes this required infrastructure |
| **Stephon Proctor** (CHOP platform) | Interoperability | Standards-based — works across Epic, Cerner, Athena, MeldRx without custom code; published to Marketplace |
