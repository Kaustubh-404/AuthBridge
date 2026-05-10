# AuthBridge — 3-minute Demo Video Script

The hackathon demands a video under 3 minutes. This script is timed to
2:50 with 10 seconds of buffer. Every second is doing work.

## The big idea

Three acts:
1. **The wound** (0:00–0:30) — show how badly PA hurts patients today.
2. **The cure** (0:30–2:10) — live demo on Prompt Opinion.
3. **The math** (2:10–2:50) — what scales when this ships.

Camera stays on screen the whole time. No talking head. Voiceover.

---

## ACT 1 — The wound (0:00–0:30)

**[On screen — black, white text fading in]**
> Right now, somewhere in America, a physician is on hold with a payer.

**[Cut — title card with three stark numbers]**
> 39 prior auth requests every physician handles per week.
> 13 hours of their time.
> 23% of physicians have had a PA delay land a patient in the hospital.

**Voiceover (calm, factual):**
> "Prior authorization is the most dangerous administrative process in
> American medicine. It costs $1.3 billion a year, delays care for 93% of
> patients, and a federal mandate makes its replacement legally required
> by January 2027. Today we're showing you what runs on top of that
> mandate."

**[Cut — AuthBridge logo + tagline]**
> AuthBridge — Autonomous Prior Authorization on MCP, A2A, and FHIR.

---

## ACT 2 — The cure (0:30–2:10)

### Scene 1 — Setup (0:30–0:45)

**[On screen — Prompt Opinion platform, AuthBridge agent in the registry]**
> "AuthBridge ships as both an MCP server and an A2A agent on the Prompt
> Opinion platform. The agent is configured here — three skills, seven
> tools, full SHARP-on-MCP context propagation."

**[Click into the agent card, briefly show:]**
> ```
> required_scopes: patient/*.read, user/Task.write, user/Communication.write
> standards: FHIR R4, US Core 6.1, Da Vinci CRD/DTR/PAS, SMART Launch v2
> ```

### Scene 2 — Trigger from EHR (0:45–1:00)

**[On screen — simulated EHR. Provider clicks "Order: Pembrolizumab 200mg IV q3wk".]**
> "An oncologist orders Keytruda. Today, this triggers an hour of phone
> calls and faxes. With AuthBridge, it triggers a CDS Hook. The platform
> mints a SHARP context — patient ID, FHIR access token, scopes — and
> hands it to the agent."

**[Show the SHARP context envelope on screen for 2 seconds.]**

### Scene 3 — Live workflow (1:00–1:50)

**[Cut to the AuthBridge demo UI (`demo/ui/index.html`). Click "Run AuthBridge".]**

The UI animates each tool firing. Voiceover hits each one:

> "Tool 1: AuthBridge pulls the FHIR slice — conditions, labs, imaging,
> coverage. 8 parallel searches, 800 milliseconds.

> Tool 2: it asks Aetna's policy — Da Vinci CRD pattern. PA required;
> here's the six pieces of evidence Aetna wants.

> Tool 3: AuthBridge maps each requirement to a FHIR resource — PD-L1 on
> this Observation, ECOG on this one, the tissue diagnosis on the
> bronchoscopy.

> Tool 4: Claude Opus 4.7 drafts the clinical justification. The system
> prompt and the policy text are cached, so the marginal cost is four
> cents. The letter is structured JSON — every claim cites the FHIR
> resource it came from.

> Tool 5: AuthBridge builds a Da Vinci PAS bundle — the FHIR-native
> replacement for the X12 278 transaction CMS-0057-F mandates by 2027 —
> and submits it.

> Tool 6: it polls for the decision. Approved.

> Total elapsed: under four minutes. The oncologist signs and moves on."

**[On screen — green Approval card with auth number, valid-through date.]**

### Scene 4 — The denial path (1:50–2:10)

**[Cut to scenario picker, select Semaglutide. Toggle "Force denial path".]**

> "Same agent, different outcome. Cigna denies the GLP-1 — step-therapy
> criteria not met. AuthBridge already has the answer. It generates the
> appeal in thirty seconds, citing the metformin trial dates, the
> sitagliptin failure, and Cigna's own policy section.

> The American Medical Association says 81.7% of appealed denials get
> overturned. Most patients never get the appeal because nobody has time
> to write it. AuthBridge writes it."

**[Show generated appeal letter for 4 seconds.]**

---

## ACT 3 — The math (2:10–2:50)

**[On screen — clean metrics, one at a time]**

> "Per PA: eleven dollars saved, twenty-five minutes of clinician time
> recovered.

> Per 300-bed hospital: seven point seven million dollars per year in
> recovered admin spend and clinician time.

> Per CMS rule: this is built on the same standards every payer is
> required to support by January 2027 — no proprietary glue, no vendor
> lock-in, no integration project.

> Per patient: a chemo dose that starts on Monday instead of Thursday."

**[Final card]**

> AuthBridge.
> Open source. Apache 2.0.
> Published to the Prompt Opinion Marketplace.
> Built on MCP, A2A, FHIR, and SHARP-on-MCP.
>
> github.com/kaustubh/authbridge

**[End — 2:50]**

---

## Production notes

- **Screen recording:** OBS Studio, 1080p, 30fps. Use `cmd+option+i` to
  hide the cursor for clean screenshots between motion sections.
- **Voiceover:** record separately in Audacity; one take per scene; level
  to -16 LUFS. Speak unhurried — 130 wpm. Calm voice beats hype.
- **Music:** soft synth pad under the whole thing, ducked -18dB beneath
  voice. No drums.
- **Captions:** burn in. Many judges will watch on mute.
- **Lower-thirds:** every figure that hits the screen should also be
  spoken — the brain needs both.

## What to NOT do in the video

- Don't show your face. The work is on the screen.
- Don't apologize ("we built this in three days"). Judges don't care.
- Don't show terminal output that scrolls. It looks small and amateur.
  Use the `demo/ui/index.html` page instead.
- Don't overpromise compliance ("HIPAA-compliant" — say "HIPAA-aligned"
  and point to the docs).
- Don't shoot for a hype reel. These judges are doctors and ex-McKinsey
  VCs. They're allergic to it.
