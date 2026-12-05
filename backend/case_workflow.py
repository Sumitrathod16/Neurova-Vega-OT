import asyncio
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from backend.rules import (
    event_fingerprint,
    evaluate_event,
    is_out_of_order,
    normalize_text,
)
from backend.schemas import (
    CaseEventResponse,
    CasePatientContextUpdate,
    CaseQuestion,
    CaseStartRequest,
    EventContract,
    EventInput,
    EventReviewRequest,
    EventSource,
    EventStatus,
    NoteDraftUpdate,
    PatientContext,
    ScriptedEvent,
)


logger = logging.getLogger("neurova.workflow")
router = APIRouter()

BACKEND_DIR = Path(__file__).parent
load_dotenv(BACKEND_DIR / ".env")
PATIENT_PATH = BACKEND_DIR / "data" / "patient.json"
SCRIPTED_EVENTS_PATH = BACKEND_DIR / "data" / "scripted_events.json"
DATA_DIR = Path(os.environ.get("NEUROVA_DATA_DIR", BACKEND_DIR / "data")).resolve()
DATABASE_PATH = DATA_DIR / "neurova_cases.sqlite3"

PATIENT = PatientContext.model_validate_json(PATIENT_PATH.read_text(encoding="utf-8"))
_database_url = f"sqlite:///{DATABASE_PATH.as_posix()}"
engine = create_engine(_database_url, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class CaseRecord(Base):
    __tablename__ = "cases"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    status: Mapped[str] = mapped_column(String(30), default="preop")
    identity_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    ended_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class TimelineEventRecord(Base):
    __tablename__ = "timeline_events"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    type: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(1000))
    timestamp: Mapped[str] = mapped_column(String(40), index=True)
    source: Mapped[str] = mapped_column(String(30))
    confidence: Mapped[float] = mapped_column(Float)
    initial_status: Mapped[str] = mapped_column(String(30))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    evidence_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(2000), index=True)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    previous_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("timeline_events.id"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, default=1)


class EventEvidenceRecord(Base):
    __tablename__ = "event_evidence"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("timeline_events.id"), index=True)
    source: Mapped[str] = mapped_column(String(30))
    timestamp: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[float] = mapped_column(Float)
    evidence_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ReviewActionRecord(Base):
    __tablename__ = "review_actions"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("timeline_events.id"), index=True)
    action: Mapped[str] = mapped_column(String(30))
    reviewer: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))


class OperativeNoteRecord(Base):
    __tablename__ = "operative_notes"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String(30), default="draft")
    created_at: Mapped[str] = mapped_column(String(40))


class AuditLogRecord(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(100), index=True)
    action: Mapped[str] = mapped_column(String(80))
    entity_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String(40))


class FailureRecord(Base):
    __tablename__ = "case_failures"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    failure_type: Mapped[str] = mapped_column(String(50))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40))


class CasePatientContextRecord(Base):
    __tablename__ = "case_patient_context"

    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    entered_by_role: Mapped[str] = mapped_column(String(30))
    updated_at: Mapped[str] = mapped_column(String(40))


class CaseReportRecord(Base):
    __tablename__ = "case_reports"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("cases.id"), index=True)
    report_type: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str] = mapped_column(String(1000), default="")
    recorded_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    filename: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(80))
    stored_path: Mapped[str] = mapped_column(String(1000))
    uploaded_at: Mapped[str] = mapped_column(String(40))


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: dict[str, set[WebSocket]] = {}

    async def connect(self, case_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self.connections.setdefault(case_id, set()).add(websocket)

    def disconnect(self, case_id: str, websocket: WebSocket) -> None:
        self.connections.get(case_id, set()).discard(websocket)

    async def broadcast(self, case_id: str, message: dict[str, Any]) -> None:
        for websocket in tuple(self.connections.get(case_id, set())):
            try:
                await websocket.send_json(message)
            except (OSError, RuntimeError, WebSocketDisconnect):
                self.disconnect(case_id, websocket)


connection_manager = ConnectionManager()
simulation_tasks: dict[str, asyncio.Task[None]] = {}

FAILURE_TYPES = {
    "video_lost": "Video feed unavailable",
    "mic_noisy": "Microphone audio is noisy",
    "hims_stale": "HIMS context may be stale",
    "ai_offline": "Local AI is unavailable; using deterministic templates",
    "wrong_patient": "Patient identity requires re-verification",
    "laterality_conflict": "Laterality conflict requires clinician review",
    "duplicate": "Duplicate event detected",
    "late_event": "Out-of-order event requires review",
}
REPORT_MEDIA_TYPES = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
}
MAX_REPORT_BYTES = 20 * 1024 * 1024


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _ensure_case(db: Session, case_id: str) -> CaseRecord:
    if case_id != PATIENT.case_id:
        raise HTTPException(status_code=404, detail="Case not found.")
    case = db.get(CaseRecord, case_id)
    if case is None:
        case = CaseRecord(id=case_id, status="preop", identity_verified=False)
        db.add(case)
        db.commit()
    return case


def _case_patient_context(db: Session, case_id: str) -> PatientContext:
    record = db.get(CasePatientContextRecord, case_id)
    return PatientContext.model_validate(record.payload) if record else PATIENT


def _report_response(report: CaseReportRecord) -> dict[str, Any]:
    return {
        "id": report.id,
        "case_id": report.case_id,
        "type": report.report_type,
        "title": report.title,
        "summary": report.summary,
        "recorded_on": report.recorded_on,
        "filename": report.filename,
        "media_type": report.media_type,
        "uploaded_at": report.uploaded_at,
        "file_url": f"/cases/{report.case_id}/reports/{report.id}/file",
    }


def _require_active_case(db: Session, case_id: str) -> CaseRecord:
    case = _ensure_case(db, case_id)
    if case.status != "in_progress":
        raise HTTPException(status_code=409, detail="Verify identity and start the case before recording events.")
    return case


def _require_reviewable_case(db: Session, case_id: str) -> CaseRecord:
    case = _ensure_case(db, case_id)
    if case.status not in {"in_progress", "review"}:
        raise HTTPException(status_code=409, detail="Start the case before reviewing events.")
    return case


def _audit(
    db: Session,
    case_id: str,
    action: str,
    entity_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(AuditLogRecord(
        id=str(uuid.uuid4()),
        case_id=case_id,
        action=action,
        entity_id=entity_id,
        details=details or {},
        created_at=iso_utc(now_utc()),
    ))


def _latest_action(db: Session, event_id: str) -> ReviewActionRecord | None:
    return (
        db.query(ReviewActionRecord)
        .filter(ReviewActionRecord.event_id == event_id)
        .order_by(ReviewActionRecord.created_at.desc(), ReviewActionRecord.id.desc())
        .first()
    )


def _current_status(db: Session, event: TimelineEventRecord) -> EventStatus:
    action = _latest_action(db, event.id)
    if action is None:
        return EventStatus(event.initial_status)
    if action.action == "accept":
        return EventStatus.CONFIRMED
    if action.action == "reject":
        return EventStatus.REJECTED
    return EventStatus(event.initial_status)


def _current_description(db: Session, event: TimelineEventRecord) -> str:
    action = _latest_action(db, event.id)
    return action.description if action and action.description is not None else event.description


def _event_response(db: Session, event: TimelineEventRecord) -> dict[str, Any]:
    evidence = (
        db.query(EventEvidenceRecord)
        .filter(EventEvidenceRecord.event_id == event.id)
        .order_by(EventEvidenceRecord.timestamp.asc(), EventEvidenceRecord.id.asc())
        .all()
    )
    sources = list(dict.fromkeys(item.source for item in evidence)) or [event.source]
    return CaseEventResponse(
        id=event.id,
        case_id=event.case_id,
        type=event.type,
        description=_current_description(db, event),
        timestamp=parse_timestamp(event.timestamp),
        source=EventSource(event.source),
        confidence=event.confidence,
        status=_current_status(db, event),
        payload=event.payload,
        evidence_ref=event.evidence_ref,
        sources=[EventSource(source) for source in sources],
        previous_version_id=event.previous_version_id,
    ).model_dump(mode="json")


def _current_events(
    db: Session,
    case_id: str,
    *,
    include_suppressed: bool = False,
) -> list[TimelineEventRecord]:
    rows = (
        db.query(TimelineEventRecord)
        .filter(TimelineEventRecord.case_id == case_id)
        .order_by(TimelineEventRecord.timestamp.asc(), TimelineEventRecord.id.asc())
        .all()
    )
    superseded_ids = {row.previous_version_id for row in rows if row.previous_version_id}
    return [
        row for row in rows
        if row.id not in superseded_ids and (include_suppressed or not row.hidden)
    ]


def _planned_implant_conflict(
    event_type: str,
    payload: dict[str, Any],
    patient_context: PatientContext,
) -> dict[str, Any] | None:
    if event_type != "implant_scanned" or payload.get("size") is None:
        return None
    component = normalize_text(str(payload.get("component", "")))
    planned = next(
        (
            implant for implant in patient_context.planned_implants
            if normalize_text(str(implant.get("component", ""))) == component
        ),
        None,
    )
    if planned is None or str(planned.get("size")) == str(payload.get("size")):
        return None
    return {
        "planned_size": planned.get("size"),
        "scanned_size": payload.get("size"),
        "component": payload.get("component"),
    }


def ingest_case_event(
    db: Session,
    case_id: str,
    event: EventInput,
    *,
    event_id: str | None = None,
) -> dict[str, Any]:
    _require_active_case(db, case_id)
    timestamp = iso_utc(event.timestamp)
    fingerprint = event_fingerprint(event.type, event.description, event.payload)
    existing_rows = (
        db.query(TimelineEventRecord)
        .filter(
            TimelineEventRecord.case_id == case_id,
            TimelineEventRecord.fingerprint == fingerprint,
        )
        .all()
    )
    for existing in existing_rows:
        if _current_status(db, existing) == EventStatus.REJECTED:
            return {
                "event": _event_response(db, existing),
                "created": False,
                "rejected_evidence_blocked": True,
            }

    timestamp_dt = parse_timestamp(timestamp)
    for existing in _current_events(db, case_id, include_suppressed=True):
        if (
            existing.type == event.type
            and normalize_text(existing.description) == normalize_text(event.description)
            and existing.fingerprint == fingerprint
            and abs((parse_timestamp(existing.timestamp) - timestamp_dt).total_seconds()) <= 30
            and _current_status(db, existing) != EventStatus.REJECTED
        ):
            known_sources = {
                item.source for item in db.query(EventEvidenceRecord)
                .filter(EventEvidenceRecord.event_id == existing.id).all()
            }
            if event.source.value not in known_sources:
                db.add(EventEvidenceRecord(
                    id=str(uuid.uuid4()),
                    event_id=existing.id,
                    source=event.source.value,
                    timestamp=timestamp,
                    confidence=event.confidence,
                    evidence_ref=event.evidence_ref,
                ))
            _audit(db, case_id, "evidence_merged", existing.id, {"source": event.source.value})
            db.commit()
            return {
                "event": _event_response(db, existing),
                "created": False,
                "merged": True,
            }

    current_events = _current_events(db, case_id, include_suppressed=True)
    previous_timestamp = (
        max((parse_timestamp(item.timestamp) for item in current_events), default=None)
    )
    out_of_order = is_out_of_order(timestamp_dt, previous_timestamp)
    payload = dict(event.payload)
    warnings: list[str] = []
    if out_of_order:
        warnings.append("Event timestamp precedes the latest recorded event.")
    conflict = _planned_implant_conflict(event.type, payload, _case_patient_context(db, case_id))
    if conflict:
        payload["implant_conflict"] = conflict
        warnings.append("Scanned implant size differs from the planned size; verify before use.")
    status, hidden, semantic_warnings = evaluate_event(
        event.type,
        event.description,
        event.confidence,
        payload,
        out_of_order=out_of_order,
    )
    warnings.extend(semantic_warnings)
    if warnings:
        payload["rule_warnings"] = warnings

    created = TimelineEventRecord(
        id=event_id or str(uuid.uuid4()),
        case_id=case_id,
        type=event.type,
        description=event.description,
        timestamp=timestamp,
        source=event.source.value,
        confidence=event.confidence,
        initial_status=status.value,
        payload=payload,
        evidence_ref=event.evidence_ref,
        fingerprint=fingerprint,
        hidden=hidden,
        version=1,
    )
    db.add(created)
    db.flush()
    db.add(EventEvidenceRecord(
        id=str(uuid.uuid4()),
        event_id=created.id,
        source=event.source.value,
        timestamp=timestamp,
        confidence=event.confidence,
        evidence_ref=event.evidence_ref,
    ))
    _audit(db, case_id, "event_ingested", created.id, {
        "status": status.value,
        "hidden": hidden,
        "out_of_order": out_of_order,
    })
    db.commit()
    db.refresh(created)
    return {"event": _event_response(db, created), "created": True}


def initialize_case_storage() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        _ensure_case(db, PATIENT.case_id)


@router.get("/health")
def workflow_health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/cases/{case_id}")
def get_case(case_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    case = _ensure_case(db, case_id)
    patient_context = _case_patient_context(db, case_id).model_dump(mode="json")
    intake = db.get(CasePatientContextRecord, case_id)
    return {
        **patient_context,
        "intake": {
            "entered_by_role": intake.entered_by_role,
            "updated_at": intake.updated_at,
        } if intake else None,
        "status": case.status,
        "identity_verified": case.identity_verified,
        "started_at": case.started_at,
        "ended_at": case.ended_at,
        "failures": [
            {
                "type": failure.failure_type,
                "message": FAILURE_TYPES[failure.failure_type],
                "active": failure.active,
            }
            for failure in db.query(FailureRecord)
            .filter(FailureRecord.case_id == case_id, FailureRecord.active.is_(True))
            .order_by(FailureRecord.created_at.asc())
            .all()
        ],
    }


@router.put("/cases/{case_id}/context")
def update_case_context(
    case_id: str,
    body: CasePatientContextUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = _ensure_case(db, case_id)
    if case.status != "preop":
        raise HTTPException(status_code=409, detail="Patient context can only be edited before the case starts.")
    if body.context.case_id != case_id or not body.context.synthetic_only:
        raise HTTPException(status_code=422, detail="This prototype accepts only synthetic context for the active demo case.")
    patient = body.context.patient
    procedure = body.context.procedure
    team = body.context.team
    age = patient.get("age")
    if (
        not str(patient.get("name", "")).strip()
        or not str(patient.get("id", "")).strip()
        or not isinstance(age, int)
        or isinstance(age, bool)
        or not 0 <= age <= 120
        or not str(procedure.get("name", "")).strip()
        or procedure.get("side") not in {"left", "right", "bilateral", "not applicable"}
        or not str(team.get("surgeon", "")).strip()
        or not str(team.get("anaesthetist", "")).strip()
    ):
        raise HTTPException(status_code=422, detail="Patient, procedure, side, age, surgeon, and anaesthetist fields are invalid.")
    if any(
        not isinstance(item.get("value"), (int, float)) or not str(item.get("name", "")).strip()
        for item in body.context.labs
    ):
        raise HTTPException(status_code=422, detail="Laboratory values need a name and numeric value.")
    payload = body.context.model_dump(mode="json")
    record = db.get(CasePatientContextRecord, case_id)
    if record is None:
        record = CasePatientContextRecord(
            case_id=case_id,
            payload=payload,
            entered_by_role=body.entered_by_role,
            updated_at=iso_utc(now_utc()),
        )
        db.add(record)
    else:
        record.payload = payload
        record.entered_by_role = body.entered_by_role
        record.updated_at = iso_utc(now_utc())
    _audit(db, case_id, "patient_context_updated", case_id, {"entered_by_role": body.entered_by_role})
    db.commit()
    return {
        "context": payload,
        "intake": {"entered_by_role": record.entered_by_role, "updated_at": record.updated_at},
    }


@router.get("/cases/{case_id}/reports")
def get_case_reports(case_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    _ensure_case(db, case_id)
    reports = (
        db.query(CaseReportRecord)
        .filter(CaseReportRecord.case_id == case_id)
        .order_by(CaseReportRecord.uploaded_at.desc())
        .all()
    )
    return {"case_id": case_id, "reports": [_report_response(report) for report in reports]}


@router.post("/cases/{case_id}/reports")
async def upload_case_report(
    case_id: str,
    request: Request,
    report_type: Literal["blood", "xray", "mri", "other"],
    title: str = Query(min_length=1, max_length=120),
    summary: str = Query(default="", max_length=1000),
    recorded_on: date | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _ensure_case(db, case_id)
    if not title.strip():
        raise HTTPException(status_code=422, detail="Report title cannot be blank.")
    media_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip().lower()
    extension = REPORT_MEDIA_TYPES.get(media_type)
    if extension is None:
        raise HTTPException(status_code=415, detail="Reports must be PDF, JPEG, or PNG files.")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_REPORT_BYTES:
            raise HTTPException(status_code=413, detail="Report exceeds the 20 MB prototype limit.")
        content.extend(chunk)
    if not content:
        raise HTTPException(status_code=400, detail="The report file is empty.")

    report_id = str(uuid.uuid4())
    reports_dir = DATA_DIR / "case-reports" / case_id
    reports_dir.mkdir(parents=True, exist_ok=True)
    stored_path = reports_dir / f"{report_id}{extension}"
    await asyncio.to_thread(stored_path.write_bytes, bytes(content))
    filename = unquote(request.headers.get("x-filename", f"{title}{extension}"))
    filename = Path(filename).name[:255]
    report = CaseReportRecord(
        id=report_id,
        case_id=case_id,
        report_type=report_type,
        title=title.strip(),
        summary=summary.strip(),
        recorded_on=recorded_on.isoformat() if recorded_on else None,
        filename=filename or f"{report_id}{extension}",
        media_type=media_type,
        stored_path=str(stored_path),
        uploaded_at=iso_utc(now_utc()),
    )
    db.add(report)
    _audit(db, case_id, "patient_report_uploaded", report_id, {"type": report_type})
    db.commit()
    return _report_response(report)


@router.get("/cases/{case_id}/reports/{report_id}/file")
def get_case_report_file(case_id: str, report_id: str, db: Session = Depends(get_db)) -> FileResponse:
    _ensure_case(db, case_id)
    report = db.get(CaseReportRecord, report_id)
    if report is None or report.case_id != case_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    path = Path(report.stored_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Stored report file is missing.")
    return FileResponse(
        path,
        media_type=report.media_type,
        filename=report.filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/cases/{case_id}/start")
def start_case(
    case_id: str,
    body: CaseStartRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = _ensure_case(db, case_id)
    if not body.identity_verified:
        raise HTTPException(status_code=409, detail="Identity verification is required before starting the case.")
    if case.status != "preop":
        raise HTTPException(status_code=409, detail="Reset the demo case before starting it again.")
    case.identity_verified = True
    case.status = "in_progress"
    case.started_at = iso_utc(now_utc())
    case.ended_at = None
    _audit(db, case_id, "case_started", case_id, {"identity_verified": True})
    db.commit()
    return {"case_id": case_id, "status": case.status, "started_at": case.started_at}


@router.post("/cases/{case_id}/end")
def end_case(case_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    case = _require_active_case(db, case_id)
    case.status = "review"
    case.ended_at = iso_utc(now_utc())
    _audit(db, case_id, "case_ended", case_id, {"ended_at": case.ended_at})
    db.commit()
    return {"case_id": case_id, "status": case.status, "ended_at": case.ended_at}


@router.get("/cases/{case_id}/events")
def get_case_events(
    case_id: str,
    include_suppressed: bool = False,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _ensure_case(db, case_id)
    events = [
        _event_response(db, event)
        for event in _current_events(db, case_id, include_suppressed=include_suppressed)
    ]
    return {"case_id": case_id, "events": events}


@router.post("/cases/{case_id}/events")
async def post_case_event(
    case_id: str,
    body: EventInput,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    result = ingest_case_event(db, case_id, body)
    await connection_manager.broadcast(case_id, {
        "event": "timeline_event",
        "data": result["event"],
        "created": result["created"],
    })
    return result


@router.patch("/events/{event_id}/review")
async def review_event(
    event_id: str,
    body: EventReviewRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    event = db.get(TimelineEventRecord, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    case = _require_reviewable_case(db, event.case_id)
    current_rows = _current_events(db, event.case_id, include_suppressed=True)
    if event not in current_rows:
        raise HTTPException(status_code=409, detail="Superseded event versions cannot be reviewed.")

    result_event = event
    if body.action == "edit":
        if body.description is None:
            raise HTTPException(status_code=422, detail="An edited description is required.")
        new_id = str(uuid.uuid4())
        new_description = body.description.strip()
        new_status, hidden, warnings = evaluate_event(
            event.type,
            new_description,
            event.confidence,
            event.payload,
        )
        new_payload = dict(event.payload)
        if warnings:
            new_payload["rule_warnings"] = warnings
        result_event = TimelineEventRecord(
            id=new_id,
            case_id=event.case_id,
            type=event.type,
            description=new_description,
            timestamp=event.timestamp,
            source=event.source,
            confidence=event.confidence,
            initial_status=new_status.value,
            payload=new_payload,
            evidence_ref=event.evidence_ref,
            fingerprint=event_fingerprint(event.type, new_description, new_payload),
            hidden=hidden,
            previous_version_id=event.id,
            version=event.version + 1,
        )
        db.add(result_event)
        db.flush()
        for evidence in db.query(EventEvidenceRecord).filter(EventEvidenceRecord.event_id == event.id).all():
            db.add(EventEvidenceRecord(
                id=str(uuid.uuid4()),
                event_id=new_id,
                source=evidence.source,
                timestamp=evidence.timestamp,
                confidence=evidence.confidence,
                evidence_ref=evidence.evidence_ref,
            ))
        db.add(ReviewActionRecord(
            id=str(uuid.uuid4()),
            event_id=event.id,
            action="supersede",
            reviewer=body.reviewer,
            description=None,
            created_at=iso_utc(now_utc()),
        ))
        db.add(ReviewActionRecord(
            id=str(uuid.uuid4()),
            event_id=new_id,
            action="accept",
            reviewer=body.reviewer,
            description=None,
            created_at=iso_utc(now_utc()),
        ))
        audit_action = "event_edited"
    else:
        action = "accept" if body.action == "accept" else "reject"
        db.add(ReviewActionRecord(
            id=str(uuid.uuid4()),
            event_id=event.id,
            action=action,
            reviewer=body.reviewer,
            description=None,
            created_at=iso_utc(now_utc()),
        ))
        audit_action = f"event_{action}ed" if action == "accept" else "event_rejected"

    _audit(db, case.id, audit_action, result_event.id, {
        "reviewer": body.reviewer,
        "previous_version_id": event.id if result_event.id != event.id else None,
    })
    db.commit()
    db.refresh(result_event)
    response_event = _event_response(db, result_event)
    await connection_manager.broadcast(event.case_id, {
        "event": "timeline_event",
        "data": response_event,
        "review_action": body.action,
    })
    return {"event": response_event, "audit_recorded": True}


def _not_documented(patient_context: PatientContext = PATIENT) -> dict[str, str]:
    return {
        "answer": "Not documented in the available patient context.",
        "source": "available patient context",
        "status": "not_documented",
        "last_updated": max(patient_context.last_synced.values()).isoformat(),
    }


def _question_answer(db: Session, case_id: str, question: str) -> dict[str, str]:
    normalized = question.casefold()
    patient_context = _case_patient_context(db, case_id)
    if any(token in normalized for token in ("report", "x-ray", "xray", "mri", "imaging")):
        report_type = (
            "blood" if "blood" in normalized or "lab" in normalized
            else "xray" if "x-ray" in normalized or "xray" in normalized or "imaging" in normalized
            else "mri" if "mri" in normalized
            else None
        )
        reports = db.query(CaseReportRecord).filter(CaseReportRecord.case_id == case_id)
        if report_type:
            reports = reports.filter(CaseReportRecord.report_type == report_type)
        report_items = reports.order_by(CaseReportRecord.uploaded_at.desc()).all()
        if not report_items:
            if report_type == "blood" and patient_context.labs:
                lab_text = "; ".join(
                    f"{item['name']}: {item['value']} {item.get('unit', '')}".strip()
                    for item in patient_context.labs
                )
                return {
                    "answer": f"Recorded laboratory values: {lab_text}. Verify against the source report.",
                    "source": "Manually entered synthetic patient context",
                    "status": "review_required",
                    "last_updated": patient_context.last_synced["labs"].isoformat(),
                }
            return _not_documented(patient_context)
        report = report_items[0]
        summary = f" Typed summary: {report.summary}" if report.summary else " No report contents have been transcribed into the case context."
        return {
            "answer": f"{report.title} ({report.report_type.upper()}) uploaded; verify the source document before use.{summary}",
            "source": f"Uploaded report · {report.filename}",
            "status": "review_required",
            "last_updated": report.uploaded_at,
        }
    if any(token in normalized for token in ("allerg", "latex")):
        allergy = patient_context.allergies[0] if patient_context.allergies else None
        if allergy is None:
            return _not_documented(patient_context)
        last_updated = patient_context.last_synced["allergies"].isoformat()
        return {
            "answer": f"{allergy['substance'].capitalize()} allergy recorded; reaction: {allergy['reaction']}.",
            "source": "HIMS · synthetic allergy list",
            "status": "imported",
            "last_updated": last_updated,
        }
    if any(token in normalized for token in ("prior surgery", "previous surgery", "past surgery", "surgical history")):
        prior = patient_context.prior_surgeries[0] if patient_context.prior_surgeries else None
        if prior is None:
            return _not_documented(patient_context)
        return {
            "answer": f"{prior['procedure'].capitalize()} recorded on {prior['date']}.",
            "source": "HIMS · synthetic surgical history",
            "status": "imported",
            "last_updated": patient_context.last_synced["prior_surgeries"].isoformat(),
        }
    if any(token in normalized for token in ("implant", "femoral", "tibial")):
        implants = "; ".join(
            f"{item['component']} size {item['size']}"
            for item in patient_context.planned_implants
        )
        return {
            "answer": f"Planned implants: {implants}. These are planned sizes, not confirmation of implantation.",
            "source": "HIMS · synthetic surgical plan",
            "status": "imported",
            "last_updated": patient_context.last_synced["planned_implants"].isoformat(),
        }
    if any(token in normalized for token in ("lab", "haemoglobin", "hemoglobin", "hb")):
        if not patient_context.labs:
            return _not_documented(patient_context)
        lab_text = "; ".join(
            f"{item['name']}: {item['value']} {item.get('unit', '')}".strip()
            for item in patient_context.labs
        )
        return {
            "answer": f"Recorded laboratory values: {lab_text}. Verify against the source report.",
            "source": "Synthetic laboratory results",
            "status": "imported",
            "last_updated": patient_context.last_synced["labs"].isoformat(),
        }
    if "tourniquet" in normalized:
        events = _current_events(db, case_id, include_suppressed=True)
        inflations = [item for item in events if item.type == "tourniquet_inflated"]
        deflations = [item for item in events if item.type == "tourniquet_deflated"]
        if not inflations or not deflations:
            return _not_documented(patient_context)
        start = max(inflations, key=lambda item: item.timestamp)
        end = min(
            (item for item in deflations if item.timestamp >= start.timestamp),
            key=lambda item: item.timestamp,
            default=None,
        )
        if end is None:
            return _not_documented(patient_context)
        elapsed = max(0, int((parse_timestamp(end.timestamp) - parse_timestamp(start.timestamp)).total_seconds()))
        minutes, seconds = divmod(elapsed, 60)
        confirmed = (
            _current_status(db, start) == EventStatus.CONFIRMED
            and _current_status(db, end) == EventStatus.CONFIRMED
        )
        return {
            "answer": f"Recorded tourniquet duration: {minutes} minutes {seconds} seconds, computed from the recorded inflation and deflation timestamps.",
            "source": f"{start.source} and {end.source}",
            "status": "confirmed" if confirmed else "review_required",
            "last_updated": end.timestamp,
        }
    return _not_documented()


@router.post("/cases/{case_id}/qa")
def ask_case_question(
    case_id: str,
    body: CaseQuestion,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    _ensure_case(db, case_id)
    return _question_answer(db, case_id, body.question.strip())


def validate_note(content: str, trusted_context: str) -> list[str]:
    errors: list[str] = []
    note_numbers = set(re.findall(r"(?<![A-Za-z])\d+(?:\.\d+)?", content))
    trusted_numbers = set(re.findall(r"(?<![A-Za-z])\d+(?:\.\d+)?", trusted_context))
    if note_numbers - trusted_numbers:
        errors.append("Note contains a number not present in approved source data.")

    note_sides = {value.casefold() for value in re.findall(r"\b(?:left|right|bilateral)\b", content, re.IGNORECASE)}
    trusted_sides = {value.casefold() for value in re.findall(r"\b(?:left|right|bilateral)\b", trusted_context, re.IGNORECASE)}
    if note_sides - trusted_sides:
        errors.append("Note contains laterality not present in approved source data.")

    note_sizes = {value.casefold() for value in re.findall(r"\bsize\s*(\d+)\b", content, re.IGNORECASE)}
    trusted_sizes = {value.casefold() for value in re.findall(r"\bsize\s*(\d+)\b", trusted_context, re.IGNORECASE)}
    if note_sizes - trusted_sizes:
        errors.append("Note contains an implant size not present in approved source data.")
    return errors


def _trusted_note_context(
    confirmed_events: list[TimelineEventRecord],
    patient_context: PatientContext = PATIENT,
) -> str:
    trusted_context = json.dumps(patient_context.model_dump(mode="json"), ensure_ascii=False)
    trusted_context += "\n" + "\n".join(
        f"{item.description} {item.payload} {item.timestamp}"
        for item in confirmed_events
    )
    return trusted_context


def _build_note(db: Session, case_id: str) -> tuple[str, list[str]]:
    patient_context = _case_patient_context(db, case_id)
    events = _current_events(db, case_id, include_suppressed=True)
    confirmed_events = [
        item for item in events if _current_status(db, item) == EventStatus.CONFIRMED
    ]
    confirmed_events.sort(key=lambda item: item.timestamp)
    if any(_current_status(db, item) == EventStatus.REVIEW_REQUIRED for item in events):
        raise HTTPException(status_code=409, detail="Review all uncertain events before generating the operative note.")

    event_text = "\n".join(
        f"- {item.timestamp} · {item.source}: {_current_description(db, item)}"
        for item in confirmed_events
    ) or "Not documented in the available confirmed events."
    implant_text = "\n".join(
        f"- {_current_description(db, item)}"
        for item in confirmed_events
        if item.type in {"implant_scanned", "implant_implanted"}
    ) or "Not documented."
    blood_loss = next(
        (
            _current_description(db, item)
            for item in confirmed_events
            if item.type == "estimated_blood_loss"
        ),
        "Not documented.",
    )
    closure = next(
        (
            _current_description(db, item)
            for item in confirmed_events
            if item.type == "closure_documented"
        ),
        "Not documented.",
    )
    patient = patient_context.patient
    procedure = patient_context.procedure
    content = (
        "DRAFT OPERATIVE NOTE — REQUIRES CLINICIAN REVIEW\n\n"
        f"Patient: {patient['name']} · {patient['id']}\n"
        f"Procedure: {procedure['name']}.\n"
        "Pre-operative diagnosis: Not documented in the available patient context.\n\n"
        f"Confirmed events:\n{event_text}\n\n"
        f"Implants: {implant_text}\n"
        f"Estimated blood loss: {blood_loss}\n"
        f"Closure: {closure}\n"
        "Specimen disposition: Not documented.\n\n"
        "This deterministic synthetic draft contains confirmed facts only. Review all source evidence before sign-off."
    )
    return content, validate_note(
        content,
        _trusted_note_context(confirmed_events, patient_context),
    )


@router.post("/cases/{case_id}/note")
def generate_case_note(
    case_id: str,
    body: NoteDraftUpdate | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = _ensure_case(db, case_id)
    if case.status != "review":
        raise HTTPException(status_code=409, detail="End the case before generating its operative note.")
    if body is None:
        content, errors = _build_note(db, case_id)
    else:
        content = body.content
        confirmed_events = [
            item for item in _current_events(db, case_id, include_suppressed=True)
            if _current_status(db, item) == EventStatus.CONFIRMED
        ]
        errors = validate_note(
            content,
            _trusted_note_context(confirmed_events, _case_patient_context(db, case_id)),
        )
    if errors:
        raise HTTPException(status_code=422, detail={"message": "Generated note failed safety validation.", "errors": errors})
    latest_note = (
        db.query(OperativeNoteRecord)
        .filter(OperativeNoteRecord.case_id == case_id)
        .order_by(OperativeNoteRecord.version.desc())
        .first()
    )
    if body is not None and latest_note is not None and latest_note.status == "signed":
        raise HTTPException(status_code=409, detail="A signed note version cannot be edited.")
    version = (
        db.query(OperativeNoteRecord)
        .filter(OperativeNoteRecord.case_id == case_id)
        .count()
        + 1
    )
    note = OperativeNoteRecord(
        id=str(uuid.uuid4()),
        case_id=case_id,
        version=version,
        content=content,
        status="draft",
        created_at=iso_utc(now_utc()),
    )
    db.add(note)
    _audit(db, case.id, "note_generated", note.id, {"version": version, "validated": True})
    db.commit()
    return {
        "id": note.id,
        "case_id": case_id,
        "version": version,
        "content": content,
        "status": note.status,
        "validated": True,
    }


@router.post("/cases/{case_id}/note/sign")
def sign_case_note(
    case_id: str,
    reviewer: str = Query(min_length=1, max_length=100),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = _ensure_case(db, case_id)
    if case.status != "review":
        raise HTTPException(status_code=409, detail="End the case before signing its operative note.")
    note = (
        db.query(OperativeNoteRecord)
        .filter(OperativeNoteRecord.case_id == case_id)
        .order_by(OperativeNoteRecord.version.desc())
        .first()
    )
    if note is None:
        raise HTTPException(status_code=404, detail="Generate a note before sign-off.")
    if note.status == "signed":
        raise HTTPException(status_code=409, detail="This note version is already signed.")
    if any(
        _current_status(db, item) == EventStatus.REVIEW_REQUIRED
        for item in _current_events(db, case_id, include_suppressed=True)
    ):
        raise HTTPException(status_code=409, detail="Resolve all review-required events before sign-off.")
    confirmed_events = [
        item for item in _current_events(db, case_id, include_suppressed=True)
        if _current_status(db, item) == EventStatus.CONFIRMED
    ]
    errors = validate_note(
        note.content,
        _trusted_note_context(confirmed_events, _case_patient_context(db, case_id)),
    )
    if errors:
        raise HTTPException(status_code=422, detail={"message": "Note failed safety validation.", "errors": errors})
    note.status = "signed"
    _audit(db, case.id, "note_signed", note.id, {"reviewer": reviewer, "version": note.version})
    db.commit()
    return {"note_id": note.id, "version": note.version, "status": note.status, "reviewer": reviewer}


async def _run_simulation(case_id: str, interval_seconds: float) -> None:
    try:
        scripted_events = [
            ScriptedEvent.model_validate(item)
            for item in json.loads(SCRIPTED_EVENTS_PATH.read_text(encoding="utf-8"))
        ]
        for scripted_event in scripted_events:
            await asyncio.sleep(interval_seconds)
            event = EventInput(
                type=scripted_event.type,
                description=scripted_event.description,
                timestamp=scripted_event.timestamp,
                source=scripted_event.source,
                confidence=scripted_event.confidence,
                payload=scripted_event.payload,
                evidence_ref=scripted_event.evidence_ref,
            )
            with SessionLocal() as db:
                result = ingest_case_event(
                    db,
                    case_id,
                    event,
                    event_id=scripted_event.id,
                )
            await connection_manager.broadcast(case_id, {
                "event": "timeline_event",
                "data": result["event"],
                "created": result["created"],
                "simulated": True,
            })
        await connection_manager.broadcast(case_id, {"event": "simulation_complete"})
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Case simulation failed for %s", case_id)
        await connection_manager.broadcast(case_id, {
            "event": "simulation_failed",
            "message": "The scripted event feed stopped unexpectedly. Check the backend logs.",
        })


@router.post("/cases/{case_id}/simulate")
async def simulate_case(
    case_id: str,
    interval_seconds: float = Query(default=7.5, ge=0, le=30),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_active_case(db, case_id)
    task = simulation_tasks.get(case_id)
    if task and not task.done():
        raise HTTPException(status_code=409, detail="A simulation is already running for this case.")
    task = asyncio.create_task(_run_simulation(case_id, interval_seconds))
    simulation_tasks[case_id] = task
    task.add_done_callback(lambda completed: simulation_tasks.pop(case_id, None) if simulation_tasks.get(case_id) is completed else None)
    return {
        "status": "started",
        "case_id": case_id,
        "events_expected": 12,
        "estimated_duration_seconds": 12 * interval_seconds,
    }


@router.post("/cases/{case_id}/fail/{failure_type}")
async def inject_failure(
    case_id: str,
    failure_type: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    case = _ensure_case(db, case_id)
    if failure_type not in FAILURE_TYPES:
        raise HTTPException(status_code=404, detail="Unknown demo failure type.")
    failure = FailureRecord(
        id=str(uuid.uuid4()),
        case_id=case_id,
        failure_type=failure_type,
        active=True,
        created_at=iso_utc(now_utc()),
    )
    db.add(failure)
    _audit(db, case.id, "failure_injected", failure.id, {"type": failure_type})
    db.commit()
    result = {
        "id": failure.id,
        "type": failure_type,
        "message": FAILURE_TYPES[failure_type],
        "active": True,
    }
    await connection_manager.broadcast(case_id, {"event": "failure", "data": result})
    return result


@router.post("/cases/{case_id}/reset")
async def reset_case(case_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    case = _ensure_case(db, case_id)
    task = simulation_tasks.pop(case_id, None)
    if task and not task.done():
        task.cancel()
    event_ids = [
        item.id for item in db.query(TimelineEventRecord)
        .filter(TimelineEventRecord.case_id == case_id).all()
    ]
    if event_ids:
        db.query(ReviewActionRecord).filter(ReviewActionRecord.event_id.in_(event_ids)).delete(synchronize_session=False)
        db.query(EventEvidenceRecord).filter(EventEvidenceRecord.event_id.in_(event_ids)).delete(synchronize_session=False)
        db.query(TimelineEventRecord).filter(TimelineEventRecord.id.in_(event_ids)).delete(synchronize_session=False)
    db.query(OperativeNoteRecord).filter(OperativeNoteRecord.case_id == case_id).delete(synchronize_session=False)
    db.query(FailureRecord).filter(FailureRecord.case_id == case_id).delete(synchronize_session=False)
    reports = db.query(CaseReportRecord).filter(CaseReportRecord.case_id == case_id).all()
    report_directory = (DATA_DIR / "case-reports" / case_id).resolve()
    for report in reports:
        report_path = Path(report.stored_path).resolve()
        if report_directory not in report_path.parents:
            raise RuntimeError("Stored report path is outside the case report directory.")
        report_path.unlink(missing_ok=True)
    db.query(CaseReportRecord).filter(CaseReportRecord.case_id == case_id).delete(synchronize_session=False)
    db.query(CasePatientContextRecord).filter(CasePatientContextRecord.case_id == case_id).delete(synchronize_session=False)
    db.query(AuditLogRecord).filter(AuditLogRecord.case_id == case_id).delete(synchronize_session=False)
    case.status = "preop"
    case.identity_verified = False
    case.started_at = None
    case.ended_at = None
    _audit(db, case_id, "case_reset", case_id)
    db.commit()
    await connection_manager.broadcast(case_id, {"event": "case_reset", "case_id": case_id})
    return {"case_id": case_id, "status": "preop", "reset": "true"}


@router.websocket("/ws/{case_id}")
async def case_event_stream(websocket: WebSocket, case_id: str) -> None:
    if case_id != PATIENT.case_id:
        await websocket.close(code=1008)
        return
    await connection_manager.connect(case_id, websocket)
    try:
        with SessionLocal() as db:
            events = [
                _event_response(db, item)
                for item in _current_events(db, case_id)
            ]
        await websocket.send_json({"event": "snapshot", "data": events})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        connection_manager.disconnect(case_id, websocket)
