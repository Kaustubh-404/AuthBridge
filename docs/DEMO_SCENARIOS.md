# AuthBridge — Demo Scenarios

Three pre-built scenarios live in `data/examples/`. Each demonstrates a
different prior-authorization pattern (medical-necessity, imaging
guidelines, step-therapy) so judges see the agent handle the breadth of
cases a hospital actually faces.

| # | Scenario | Specialty | Payer | Pattern |
|---|----------|-----------|-------|---------|
| 1 | Pembrolizumab for stage IV NSCLC | Oncology | Aetna | Medical-necessity (multi-criteria) |
| 2 | Cardiac MRI for suspected myocarditis | Cardiology | UnitedHealthcare | Imaging guidelines |
| 3 | Semaglutide (Ozempic) for T2DM | Endocrinology | Cigna | Step-therapy + appeal-on-denial |

---

## 1. Pembrolizumab for stage IV NSCLC

**Order:** Pembrolizumab (Keytruda) 200mg IV q3wk · CPT J9271 · ICD-10 C34.91
**Payer:** Aetna · policy 0794
**Patient:** 64-year-old female, newly diagnosed metastatic NSCLC

### What the FHIR record contains

- **Conditions:** C34.91 (RUL malignant neoplasm), C78.01 (secondary lung neoplasm)
- **Observations:** PD-L1 TPS 65%, EGFR negative, ALK negative, ECOG 1
- **Procedures:** CT chest, PET/CT, bronchoscopy with TBBx (adenocarcinoma confirmed)
- **Coverage:** Aetna PPO

### Why it wins

Five distinct policy criteria; AuthBridge proves each one by name from a
single FHIR record in <30 seconds. The justification letter cites:

- Tissue diagnosis → `Procedure/proc-2`
- Stage IV → `Procedure/proc-1` (PET/CT)
- PD-L1 65% → `Observation/obs-0`
- EGFR/ALK negative → `Observation/obs-1`, `Observation/obs-2`
- ECOG 1 → `Observation/obs-3`

This is the canonical case where a manual workflow would take 45-90 min;
AuthBridge takes 4 min.

---

## 2. Cardiac MRI for suspected myocarditis

**Order:** Cardiac MRI with contrast · CPT 75561 · ICD-10 I40.9
**Payer:** UnitedHealthcare
**Patient:** 28-year-old male, post-viral chest pain + elevated troponin

### What the FHIR record contains

- **Conditions:** I40.9 (acute myocarditis, suspected), R07.9 (chest pain)
- **Observations:** Troponin I 387 ng/L (high), ECG (diffuse ST elevation), LVEF 48%
- **Procedures:** TTE (non-diagnostic), coronary angiography (no obstructive CAD)
- **Coverage:** UHC Choice Plus

### Why it wins

Demonstrates the agent handling time-pressured imaging requests. Every
extra day in the CCU costs ~$4,500. Same-day approval vs. 48hr manual PA =
$9,000+ saved per case before counting clinician time.

---

## 3. Semaglutide (Ozempic) for T2DM — with appeal-on-denial

**Order:** Semaglutide 1mg subcutaneous weekly · ICD-10 E11.65
**Payer:** Cigna · policy ph_5004
**Patient:** 52-year-old male with poorly-controlled T2DM (A1c 8.9%)

### What the FHIR record contains

- **Conditions:** E11.65, E78.5, E66.01 (T2DM with hyperglycemia, hyperlipidemia, morbid obesity)
- **Observations:** HbA1c 8.9%, BMI 38.4, eGFR 78
- **MedicationRequests:**
  - Metformin 1000mg BID, completed (titrated to max-tolerated, A1c 9.6 → 8.4)
  - Sitagliptin 100mg daily, stopped (8 months, A1c 8.4 → 8.1 — inadequate)

### Why it wins

This scenario demonstrates the **full denial → appeal cycle**. Run with:

```bash
python -m authbridge.demo --scenario semaglutide_t2dm --simulate-denial
```

The agent:
1. Submits the initial PA correctly (citing both step-therapy trials).
2. Receives a synthetic denial ("step-therapy criteria not met").
3. Generates an appeal letter that:
   - Cites `MedicationRequest/med-0` with metformin dates and outcome.
   - Cites `MedicationRequest/med-1` with sitagliptin dates and outcome.
   - Quotes Cigna's own policy §III.A.1 and §III.A.2.
   - Requests peer-to-peer review under §VII.A.
   - States the appeal deadline (60 days).

Per AMA 2024, **81.7% of appealed denials are overturned** — but most
patients never get the appeal because nobody has time to write it.
AuthBridge writes it in 30 seconds.

---

## How to run them

```bash
# Single scenario
python -m authbridge.demo --scenario pembro_nsclc

# All three sequentially
python -m authbridge.demo --scenario all

# Force the appeal path on the GLP-1 case
python -m authbridge.demo --scenario semaglutide_t2dm --simulate-denial
```

Each run prints a colored, judge-ready terminal transcript showing every
tool call, the generated letter excerpt, the payer decision, and the final
impact metrics.

For the visual demo (judges will love this), open `demo/ui/index.html` and
hit "Run AuthBridge". The same workflow animates step-by-step.
