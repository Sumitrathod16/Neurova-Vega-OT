# Neurova — Operating Theatre Co-Pilot

> **Neurova** is an AI documentation co-pilot for the operating theatre. It builds a source-labelled, time-stamped record of an operation, captures locally transcribed room audio and sampled video observations, answers VEGA-addressed questions, and drafts the operative note for clinician review.

**Status:** Hackathon prototype. Not a medical device, not clinically validated, and not for use in real patient care. Live capture must only be enabled with appropriate institutional approval and participant consent.

---

## Table of Contents

1. [Overview](#overview)
2. [Key Features](#key-features)
3. [Meet Neurova](#meet-neurova)
4. [How It Works](#how-it-works)
5. [Operating Modes](#operating-modes)
6. [Tech Stack](#tech-stack)
7. [Project Structure](#project-structure)
8. [Getting Started](#getting-started)
9. [Running the Demo](#running-the-demo)
10. [API Reference](#api-reference)
11. [Event Model and Safety Rules](#event-model-and-safety-rules)
12. [Edge Cases Handled](#edge-cases-handled)
13. [Testing](#testing)
14. [Prototype Limitations](#prototype-limitations)
15. [Roadmap](#roadmap)
16. [Privacy and Compliance](#privacy-and-compliance)
17. [License](#license)

---

## Overview

Surgical teams often write operative notes later from memory, patient data is scattered across systems, and details such as implant size, tourniquet time and blood loss are easy to miss.

Neurova addresses this without any wearable device or extra work for the surgeon:

- Loads patient and surgical-plan context from HIMS (synthetic JSON in this prototype).
- Records every event with a timestamp, a source, a confidence value and a review status.
- Lets the team ask Neurova questions during or after the case.
- Generates an editable operative note from **confirmed facts only**.

**Demo case:** Right Total Knee Replacement (synthetic patient, latex allergy, planned femoral size 4 and tibial size 3).

---

## Key Features

| Feature | Description |
|---|---|
| Patient intake | Receptionist or nurse can enter the synthetic patient/procedure context before case start |
| Reports | Attach synthetic blood, X-ray, MRI or other PDF/JPEG/PNG reports with typed summaries |
| Live timeline | Events appear in real time with source chips, confidence and status badges |
| Tourniquet timer | Derived from the start timestamp, so a page refresh never resets it |
| Implant tracker | Planned, opened and implanted are tracked separately |
| Conflict detection | Disagreeing sources (for example audio says size 4, scanner says size 5) are flagged, not guessed |
| Evidence drawer | Shows every source behind one event, plus edit history |
| Review queue | The clinician reviews only uncertain items (Accept, Edit, Reject, with keyboard shortcuts) |
| Operative note | Built from confirmed events, with "Not documented" for gaps and a Draft status until signed |
| Failure handling | Template-note fallback when the AI is offline; coverage-gap markers when video or audio drops |
| Post-operation video | Stage-marked clip ranges with local-model stage suggestions that remain unconfirmed until reviewed |
| Quiet mode | Suppresses non-critical motion and pop-ups during critical phases |

---

## Meet Neurova

Neurova is the conversational and documentation assistant. It is deliberately constrained:

**Neurova does**
- Answer questions from retrieved patient data (allergy, prior surgery, planned implant, labs, tourniquet time).
- Show the source, status and last-updated time with every answer.
- Draft the operative note from confirmed events.
- Reply "Not documented in the available patient context" when information is missing.

**Neurova does not**
- Diagnose, prescribe or recommend treatment.
- Turn an AI observation into a confirmed fact.
- Sign or finalize any document.
- Invent timestamps, implant sizes, medications, blood loss or complications.

Example:

```text
Question: Is the patient allergic to anything?
Neurova:  Latex allergy recorded.
Source:   Synthetic HIMS allergy list
Status:   Imported (active)
Updated:  <last_synced>
```

Critical values (tourniquet duration, timestamps) are computed in code. The LLM is used only to phrase answers and draft the note, and its output passes through a validator.

---

## How It Works

```text
HIMS / anaesthesia / implant scanner / audio / video (simulated feed)
                    |
                    v
          Rules engine (no LLM)
   confidence, dedup, validation, semantics
                    |
                    v
   Append-only event ledger (SQLite) + audit log
                    |
          WebSocket broadcast
                    v
   Vite/React dashboard: intake, reports, timeline, timer, Q&A (Neurova)
                    |
                    v
      Review queue -> Note generator -> Validator
                    |
                    v
        Editable note (Draft until clinician signs)
```

Principle: **save to the database first, then broadcast**, so no event is lost. The timeline keeps working even if the LLM, video or audio fails.

---

## Operating Modes

Neurova adapts to existing theatre infrastructure, since not every OT has a usable camera.

| Mode | Inputs | Use case |
|---|---|---|
| 1. Documentation | HIMS, anaesthesia, implant scans, end-of-case review | OTs with no camera or microphone |
| 2. Audio-assisted | Mode 1 plus fixed room microphone | OTs with approved audio |
| 3. Procedure-video | Mode 1 plus read-only laparoscopic/endoscopic feed | Minimally invasive OTs |
| 4. Full observation | All of the above plus approved room cameras | Fully equipped OTs |

The prototype demonstrates Mode 1 with a scripted feed that simulates the other sources.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Design | Figma (variables, Smart Animate) |
| Frontend | Vite, React, JavaScript, CSS, Lucide |
| Backend | Python, FastAPI, Uvicorn, Pydantic |
| Database | SQLite via SQLAlchemy (PostgreSQL planned) |
| Real-time | FastAPI WebSockets |
| Rules engine | Plain Python |
| Local models | Ollama (optional for local chat and vision features) |
| Speech (optional) | faster-whisper |
| Vision (optional) | OpenCV |
| Testing | Python unittest, Vite production build |

---

## Project Structure

```text
src/
├── App.jsx                   # Dashboard and case API integration
├── WorkflowStages.jsx        # Pre-op, review, note and closeout panels
├── useCaseSocket.js          # Case event WebSocket
└── LiveCapture.jsx           # Optional local audio/video capture
backend/
├── main.py                   # FastAPI app and live capture routes
├── case_workflow.py          # Case API, persistence and simulator
├── rules.py                  # Event validation and risk rules
├── schemas.py                # Event and patient contracts
├── data/                     # Synthetic patient and scripted event fixtures
└── tests/
CONTRACTS.md
README.md
```

The `vega/` directory contains the VEGA assistant source and the local API bridge used by the dashboard. See [vega/README.md](./vega/README.md) for VEGA-specific setup. Local environments and memory databases are intentionally excluded from version control.

---

## Getting Started

### Prerequisites

- Node.js 20 or later
- Python 3.12 or later
- Git
- Ollama and the configured local models are optional for the scripted workflow; see the environment setup below for model-backed features.

### 1. Clone

```bash
git clone <your-repo-url> neurova
cd neurova
```

### 2. Backend

```bash
python -m venv .venv
.venv\Scripts\activate           # Windows PowerShell
pip install -r backend\requirements.txt
Copy-Item backend\.env.example backend\.env
python -m uvicorn backend.main:app --reload --port 8000
```

### 3. Frontend

```bash
npm install
npm run dev                      # http://localhost:5173
```

### Environment variables

```text
NEUROVA_LOCAL_MODEL_URL=http://127.0.0.1:11434/api/chat
NEUROVA_VISION_MODEL=moondream
NEUROVA_CHAT_MODEL=llama3.2:3b
NEUROVA_ASR_MODEL_PATH=C:\models\faster-whisper-small
```

The backend uses Ollama on loopback only: a local vision model analyzes video
frames, and a local chat model answers VEGA questions. No hosted LLM provider is
configured. Install the models with Ollama before starting the backend:

```powershell
ollama pull moondream
ollama pull llama3.2:3b
```

Live capture also requires a pre-installed faster-whisper model directory. The
app does not download speech models. Configure the directory locally before
starting the backend; `/api/health/speech` reports whether local transcription is
ready. Camera and microphone permission are requested only after both local
agents pass their readiness checks.

For example, after installing backend requirements, pre-download a compatible
Whisper model to a local directory and set `NEUROVA_ASR_MODEL_PATH` to that exact
directory. With Hugging Face CLI installed, a setup-time example is:

```powershell
hf download Systran/faster-whisper-small --local-dir C:\models\faster-whisper-small
```

The path is never resolved from a remote model name at runtime.

During capture, VEGA creates timestamped audio transcripts and indexes each video
recording chunk against the selected procedure stage. Say **“Vega, …”** to submit
a recognized question to the local assistant. Transcripts and visual observations
remain pending until a clinician reviews them.
Raw short-lived WAV chunks are deleted after transcription; the saved operation
recording retains its audio track. Speaker identity is not detected, and room
transcripts may be incomplete or attributed to the wrong person. Optional spoken
replies use only a browser/device voice reported as local and require explicit
opt-in; otherwise VEGA replies in text.

---

## Running the Demo

1. Reset the synthetic demo case: `POST /cases/ORB-DEMO-003/reset`
2. In **Pre-op context**, use **Edit intake** to enter synthetic receptionist/nurse data and attach synthetic reports.
3. Check the context and reports, record the demo identity acknowledgement, then click **Start case**.
4. Ask Neurova about allergies, lab values or attached report summaries.
5. Start the simulated feed, or open **Media** and start a locally stored synthetic/de-identified recording.
6. During recording, mark the current stage. Stop capture to review the saved stage-indexed clips and pending stage suggestions.
7. Review timeline events and video cues; confirm or reject suggestions before documenting them.
8. Generate the operative note from confirmed facts and review the "Not documented" fields.
9. Reset the demo to remove the synthetic intake and attached files.

---

## API Reference

| Endpoint | Purpose |
|---|---|
| `GET /health` | Service health |
| `GET /cases/{id}` | Patient context and plan |
| `PUT /cases/{id}/context` | Save receptionist/nurse-entered synthetic context before case start |
| `GET /cases/{id}/reports` | List attached synthetic reports |
| `POST /cases/{id}/reports` | Store a local synthetic PDF/JPEG/PNG report |
| `POST /cases/{id}/start` | Start case (requires `identity_verified=true`) |
| `GET /cases/{id}/events` | Timeline |
| `POST /cases/{id}/events` | Ingest an event through the rules engine |
| `PATCH /events/{id}/review` | Accept, edit or reject |
| `POST /cases/{id}/qa` | Ask Neurova a question |
| `POST /cases/{id}/note` | Generate the operative note |
| `POST /cases/{id}/simulate` | Replay the scripted event feed |
| `POST /cases/{id}/fail/{type}` | Inject a failure for demo purposes |
| `POST /cases/{id}/reset` | Reset to a clean state |
| `GET /api/live-sessions/{id}/segments` | Build post-operation stage-indexed video clip ranges |
| `POST /api/live-sessions/{id}/events/{event}/stage-review` | Confirm or reject a suggested video stage |
| `WS /ws/{case_id}` | Live event stream |

---

## Event Model and Safety Rules

```json
{
  "id": "evt_001",
  "case_id": "CASE-001",
  "type": "tourniquet_applied",
  "description": "Tourniquet applied",
  "timestamp": "2026-11-28T09:12:08Z",
  "source": "audio",
  "confidence": 0.90,
  "status": "review_required",
  "payload": {},
  "evidence_ref": "audio-segment-17"
}
```

**Statuses:** `planned`, `imported`, `ai_observed`, `review_required`, `confirmed`, `rejected`

**Sources:** `hims`, `anaesthesia`, `barcode`, `audio`, `video`, `manual`

**Core rules**

- AI observations are drafts, never confirmed facts.
- Confidence above 0.85 and low risk becomes `ai_observed`; 0.5 to 0.85 becomes `review_required`; below 0.5 is stored but hidden.
- Numbers, laterality and implant sizes always require review.
- Same event type within 30 seconds is merged into one event with multiple sources.
- Events are append-only; edits create a new version and every change writes an audit row.
- Rejected evidence cannot re-add the same event.
- Semantic distinctions: mentioned is not administered, scanned is not implanted, planned is not implanted, requested is not used.
- Missing information is written as "Not documented", never inferred.

---

## Edge Cases Handled

- Wrong patient or laterality conflict (flagged, review required)
- Planned procedure changed mid-surgery (original plan preserved)
- Duplicate detections (merged)
- Conflicting sources, such as implant size (flagged)
- Out-of-order or late events after case end (flagged)
- Video or audio lost (coverage-gap marker, no invented events)
- HIMS data stale (last-synced time shown)
- LLM unavailable or output fails validation (deterministic template note)
- Browser refresh or reconnect (timer and timeline restored from the API; WebSocket reconnects automatically)
- Missing data (shown as "Not documented")

---

## Testing

```powershell
# Backend
python -m unittest discover -s backend\tests -v

# Frontend production build
npm run build
```

Focused tests cover event contracts, confidence and high-risk rules, duplicate merging, reject-then-redetect, versioned edits, simulation conflicts, note fact validation, and local media-pipeline persistence/readiness.

---

## Prototype Limitations

- There is no real HIMS integration. The live camera/microphone path is a local prototype and is not approved for clinical use.
- Intake and report uploads are synthetic-demo only; the prototype has no authentication, role enforcement, hospital-approved storage, or retention controls. Do not enter real patient information or upload real reports/video.
- Stage suggestions are unverified documentation cues. Clinician confirmation is required, and the assistant does not provide surgical instructions or treatment recommendations.
- Speech transcripts and sampled visual observations are unverified and can be incomplete or incorrect; clinician review is mandatory.
- A ceiling camera and microphone cannot capture every surgical detail; Neurova combines multiple sources and always requires clinician review.
- No clinical validation, regulatory clearance or security certification.
- Not for use in real patient care.

---

## Roadmap

1. Real FHIR/HL7 integration with HIMS
2. PostgreSQL, authentication, role-based access
3. Edge deployment inside the OT with offline-first operation
4. Real video and audio models trained on approved, de-identified data
5. Fine-tuning Neurova on surgeon-approved notes, with governance
6. Specialty-specific templates, plus Hindi and Marathi interfaces
7. Pilot study with a partner hospital

---

## Privacy and Compliance

A real deployment would need role-based access, encryption in transit and at rest, immutable audit logs, defined retention for any audio or video, patient and staff notice, and approval from hospital administration, biomedical engineering, IT security and compliance. Indian deployments should also review the Digital Personal Data Protection Act, 2023 and applicable ABDM guidance. Do not use real patient data with this prototype.

---

## License

Choose a license before publishing (for example MIT) and add a `LICENSE` file.
