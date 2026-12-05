# Neurova API contracts

These contracts are the source of truth for the synthetic right total knee replacement demo. Changes to event fields or enum values require updating the Pydantic models and focused contract tests.

## Event

| Field | Type | Meaning |
|---|---|---|
| `id` | string | Stable event identifier |
| `case_id` | string | Owning case |
| `type` | string | Normalized event kind |
| `description` | string | Source-labelled observation; not a clinical conclusion |
| `timestamp` | ISO 8601 datetime | Source event time |
| `source` | enum | `hims`, `anaesthesia`, `barcode`, `audio`, `video`, or `manual` |
| `confidence` | number, 0–1 | Source confidence; does not establish truth |
| `status` | enum | `ai_observed`, `review_required`, `confirmed`, `rejected`, or `suppressed` |
| `payload` | object | Structured source facts |
| `evidence_ref` | string or null | Local evidence reference |

Events are immutable. Review decisions are append-only and define the current disposition. An edit creates a new event version linked to its predecessor and an audit record. Duplicate source observations within 30 seconds are attached as additional evidence to the existing event.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Service health |
| `GET` | `/api/health` | Local AI model configuration |
| `GET` | `/cases/{id}` | Synthetic patient context and case state |
| `POST` | `/cases/{id}/start` | Start only after identity verification |
| `GET` | `/cases/{id}/events` | Ordered timeline |
| `POST` | `/cases/{id}/events` | Apply rules, persist, then broadcast |
| `PATCH` | `/events/{id}/review` | Accept, edit, or reject an event |
| `POST` | `/cases/{id}/qa` | Deterministic answers from approved case context |
| `POST` | `/cases/{id}/note` | Validated deterministic draft from confirmed facts |
| `POST` | `/cases/{id}/simulate` | Replay the 12-event scripted feed in approximately 90 seconds |
| `POST` | `/cases/{id}/fail/{type}` | Inject a demo failure |
| `POST` | `/cases/{id}/reset` | Reset the demo case |
| `WS` | `/ws/{case_id}` | Receive saved case events |

The simulator defaults to 7.5 seconds between each of 12 events. It accepts an optional bounded `interval_seconds` value for tests and rehearsals.

## Safety rules

- Confidence above `0.85` is `ai_observed` only for low-risk observations.
- Confidence from `0.5` through `0.85` requires review; lower confidence is stored as `suppressed`.
- Numbers, laterality, and implant sizes always require review.
- An implant scan records a scan, not implantation. A plan or mention is not an administered or implanted event.
- Same-type observations within 30 seconds merge their evidence sources.
- Rejecting an observation prevents an identical observation from being re-added.
- Save event and audit state before broadcasting to WebSocket clients.
- Only confirmed events enter a generated note. Missing facts remain `Not documented`.
