import asyncio
import json
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi import HTTPException
from starlette.requests import Request

from backend import case_workflow as workflow
from backend.rules import evaluate_event
from backend.schemas import (
    CasePatientContextUpdate,
    CaseStartRequest,
    EventInput,
    EventReviewRequest,
    EventSource,
    EventStatus,
    PatientContext,
    ScriptedEvent,
)


def request_with_body(content_type: str, body: bytes, headers: dict[str, str] | None = None) -> Request:
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    request_headers = [(b"content-type", content_type.encode("ascii"))]
    request_headers.extend(
        (key.lower().encode("ascii"), value.encode("ascii"))
        for key, value in (headers or {}).items()
    )
    return Request({
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/test",
        "raw_path": b"/test",
        "query_string": b"",
        "headers": request_headers,
        "server": ("test", 80),
        "client": ("test", 1234),
    }, receive)


class CaseWorkflowTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        workflow.Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.Session()
        self.db.add(workflow.CaseRecord(
            id=workflow.PATIENT.case_id,
            status="preop",
            identity_verified=False,
        ))
        self.db.commit()

    async def asyncTearDown(self) -> None:
        self.db.close()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def event(
        self,
        *,
        event_type: str = "team_confirmed",
        description: str = "The team confirmation was recorded.",
        source: EventSource = EventSource.VIDEO,
        confidence: float = 0.95,
        timestamp: datetime | None = None,
        payload: dict | None = None,
    ) -> EventInput:
        return EventInput(
            type=event_type,
            description=description,
            timestamp=timestamp or datetime(2025, 2, 12, 9, 0, tzinfo=timezone.utc),
            source=source,
            confidence=confidence,
            payload=payload or {},
        )

    def start_case(self) -> None:
        workflow.start_case(
            workflow.PATIENT.case_id,
            CaseStartRequest(identity_verified=True),
            self.db,
        )

    async def test_synthetic_json_fixtures_validate_against_contracts(self) -> None:
        patient = PatientContext.model_validate_json(
            workflow.PATIENT_PATH.read_text(encoding="utf-8"),
        )
        scripted_events = [
            ScriptedEvent.model_validate(item)
            for item in json.loads(workflow.SCRIPTED_EVENTS_PATH.read_text(encoding="utf-8"))
        ]
        self.assertTrue(patient.synthetic_only)
        self.assertEqual(len(scripted_events), 12)

    async def test_confidence_and_high_risk_rules(self) -> None:
        self.assertEqual(
            evaluate_event("team_confirmed", "The team is ready.", 0.9, {})[0],
            EventStatus.AI_OBSERVED,
        )
        self.assertEqual(
            evaluate_event("team_confirmed", "The team is ready.", 0.7, {})[0],
            EventStatus.REVIEW_REQUIRED,
        )
        self.assertEqual(
            evaluate_event("team_confirmed", "The team is ready.", 0.4, {})[0],
            EventStatus.SUPPRESSED,
        )
        self.assertEqual(
            evaluate_event("implant_scanned", "Component scanned.", 0.99, {"size": 4})[0],
            EventStatus.REVIEW_REQUIRED,
        )
        self.assertEqual(
            evaluate_event("incision", "Right-side incision observed.", 0.2, {})[0],
            EventStatus.REVIEW_REQUIRED,
        )
        warnings = evaluate_event(
            "implant_scanned",
            "Femoral component implanted.",
            0.99,
            {"state": "implanted"},
        )[2]
        self.assertTrue(warnings)

    async def test_identity_verification_is_required_to_start(self) -> None:
        with self.assertRaises(HTTPException) as error:
            workflow.start_case(
                workflow.PATIENT.case_id,
                CaseStartRequest(identity_verified=False),
                self.db,
            )
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.db.get(workflow.CaseRecord, workflow.PATIENT.case_id).status, "preop")

    async def test_intake_context_is_persisted_and_used_by_case_assistant(self) -> None:
        updated_context = workflow.PATIENT.model_copy(update={
            "patient": {**workflow.PATIENT.patient, "name": "Synthetic Intake Patient"},
            "labs": [{"name": "haemoglobin", "value": 13.1, "unit": "g/dL"}],
        })
        result = workflow.update_case_context(
            workflow.PATIENT.case_id,
            CasePatientContextUpdate(context=updated_context, entered_by_role="nurse"),
            self.db,
        )

        self.assertEqual(result["intake"]["entered_by_role"], "nurse")
        self.assertEqual(
            workflow.get_case(workflow.PATIENT.case_id, db=self.db)["patient"]["name"],
            "Synthetic Intake Patient",
        )
        answer = workflow._question_answer(self.db, workflow.PATIENT.case_id, "What are the blood reports?")
        self.assertIn("haemoglobin: 13.1 g/dL", answer["answer"])

    async def test_intake_rejects_non_synthetic_context(self) -> None:
        non_synthetic = workflow.PATIENT.model_copy(update={"synthetic_only": False})
        with self.assertRaises(HTTPException) as error:
            workflow.update_case_context(
                workflow.PATIENT.case_id,
                CasePatientContextUpdate(context=non_synthetic, entered_by_role="receptionist"),
                self.db,
            )
        self.assertEqual(error.exception.status_code, 422)

    async def test_report_upload_is_stored_locally_and_appears_in_assistant_context(self) -> None:
        body = b"%PDF-1.4 synthetic report"
        request = request_with_body(
            "application/pdf",
            body,
            {"x-filename": "blood%20panel.pdf"},
        )
        with patch.object(workflow, "DATA_DIR", Path(self.temp_dir.name)):
            report = await workflow.upload_case_report(
                workflow.PATIENT.case_id,
                request,
                "blood",
                title="Synthetic blood panel",
                summary="Haemoglobin 13.1 g/dL",
                recorded_on=date(2026, 12, 5),
                db=self.db,
            )
            listed = workflow.get_case_reports(workflow.PATIENT.case_id, db=self.db)["reports"]
            file_response = workflow.get_case_report_file(
                workflow.PATIENT.case_id,
                report["id"],
                db=self.db,
            )

        self.assertEqual(listed[0]["title"], "Synthetic blood panel")
        self.assertEqual(Path(file_response.path).read_bytes(), body)
        answer = workflow._question_answer(self.db, workflow.PATIENT.case_id, "What does the blood report show?")
        self.assertIn("Haemoglobin 13.1 g/dL", answer["answer"])

    async def test_duplicate_sources_merge_without_creating_another_event(self) -> None:
        self.start_case()
        first = self.event(timestamp=datetime(2025, 2, 12, 9, 0, tzinfo=timezone.utc))
        second = self.event(
            source=EventSource.AUDIO,
            timestamp=datetime(2025, 2, 12, 9, 0, 15, tzinfo=timezone.utc),
        )
        created = workflow.ingest_case_event(self.db, workflow.PATIENT.case_id, first)
        merged = workflow.ingest_case_event(self.db, workflow.PATIENT.case_id, second)
        events = workflow.get_case_events(workflow.PATIENT.case_id, db=self.db)["events"]

        self.assertTrue(created["created"])
        self.assertTrue(merged["merged"])
        self.assertEqual(merged["event"]["id"], created["event"]["id"])
        self.assertEqual(merged["event"]["sources"], ["video", "audio"])
        self.assertEqual(len(events), 1)

    async def test_rejected_evidence_cannot_be_added_again(self) -> None:
        self.start_case()
        event = self.event(
            event_type="implant_scanned",
            description="Femoral component size 5 scanned.",
            payload={"component": "femoral component", "size": 5},
        )
        created = workflow.ingest_case_event(self.db, workflow.PATIENT.case_id, event)
        reviewed = await workflow.review_event(
            created["event"]["id"],
            EventReviewRequest(action="reject"),
            self.db,
        )
        repeated = workflow.ingest_case_event(self.db, workflow.PATIENT.case_id, event)

        self.assertEqual(reviewed["event"]["status"], "rejected")
        self.assertTrue(repeated["rejected_evidence_blocked"])
        self.assertEqual(repeated["event"]["id"], created["event"]["id"])
        self.assertEqual(len(workflow.get_case_events(workflow.PATIENT.case_id, db=self.db)["events"]), 1)

    async def test_edit_creates_a_new_confirmed_version_and_audit_entry(self) -> None:
        self.start_case()
        created = workflow.ingest_case_event(
            self.db,
            workflow.PATIENT.case_id,
            self.event(),
        )
        edited = await workflow.review_event(
            created["event"]["id"],
            EventReviewRequest(action="edit", description="The team confirmation was verified."),
            self.db,
        )
        events = workflow.get_case_events(workflow.PATIENT.case_id, db=self.db)["events"]

        self.assertNotEqual(edited["event"]["id"], created["event"]["id"])
        self.assertEqual(edited["event"]["previous_version_id"], created["event"]["id"])
        self.assertEqual(edited["event"]["status"], "confirmed")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["description"], "The team confirmation was verified.")
        self.assertEqual(
            self.db.query(workflow.AuditLogRecord)
            .filter(workflow.AuditLogRecord.action == "event_edited")
            .count(),
            1,
        )

    async def test_simulation_merges_duplicates_and_flags_implant_conflict(self) -> None:
        self.start_case()
        with patch.object(workflow, "SessionLocal", self.Session):
            await workflow._run_simulation(workflow.PATIENT.case_id, interval_seconds=0)

        events = workflow.get_case_events(workflow.PATIENT.case_id, db=self.db)["events"]
        tourniquet = next(event for event in events if event["type"] == "tourniquet_inflated")
        scanned_femoral = next(
            event for event in events
            if event["type"] == "implant_scanned" and event["payload"]["component"] == "femoral component"
        )

        self.assertEqual(len(events), 10)
        self.assertCountEqual(tourniquet["sources"], ["anaesthesia", "audio"])
        self.assertEqual(scanned_femoral["status"], "review_required")
        self.assertEqual(scanned_femoral["payload"]["implant_conflict"]["planned_size"], 4)
        self.assertEqual(scanned_femoral["payload"]["implant_conflict"]["scanned_size"], 5)

    async def test_note_template_marks_missing_data_and_rejects_fake_numbers(self) -> None:
        self.start_case()
        workflow.end_case(workflow.PATIENT.case_id, db=self.db)
        note = workflow.generate_case_note(workflow.PATIENT.case_id, db=self.db)
        self.assertTrue(note["validated"])
        self.assertIn("Not documented.", note["content"])
        self.assertFalse(workflow.validate_note("Blood loss: 120 mL.", "Recorded 120 mL."))
        errors = workflow.validate_note("Blood loss: 999 mL.", "Recorded 120 mL.")
        self.assertTrue(errors)
        self.assertIn("number", errors[0])
