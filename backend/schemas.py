from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EventSource(StrEnum):
    HIMS = "hims"
    ANAESTHESIA = "anaesthesia"
    BARCODE = "barcode"
    AUDIO = "audio"
    VIDEO = "video"
    MANUAL = "manual"


class EventStatus(StrEnum):
    AI_OBSERVED = "ai_observed"
    REVIEW_REQUIRED = "review_required"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    SUPPRESSED = "suppressed"


class EventContract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    case_id: str
    type: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=1000)
    timestamp: datetime
    source: EventSource
    confidence: float = Field(ge=0, le=1)
    status: EventStatus
    payload: dict[str, Any] = Field(default_factory=dict)
    evidence_ref: str | None = None


class EventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=1000)
    timestamp: datetime
    source: EventSource
    confidence: float = Field(ge=0, le=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    evidence_ref: str | None = None


class ScriptedEvent(EventInput):
    id: str = Field(min_length=1, max_length=100)
    case_id: str
    status: EventStatus = EventStatus.REVIEW_REQUIRED


class CaseStartRequest(BaseModel):
    identity_verified: bool


class EventReviewRequest(BaseModel):
    action: str = Field(pattern="^(accept|edit|reject)$")
    description: str | None = Field(default=None, min_length=1, max_length=1000)
    reviewer: str = Field(default="clinician-demo", min_length=1, max_length=100)


class CaseQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class NoteDraftUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


class CaseEventResponse(EventContract):
    sources: list[EventSource] = Field(default_factory=list)
    previous_version_id: str | None = None


class PatientContext(BaseModel):
    model_config = ConfigDict(extra="allow")

    case_id: str
    synthetic_only: bool
    patient: dict[str, Any]
    procedure: dict[str, Any]
    allergies: list[dict[str, Any]]
    prior_surgeries: list[dict[str, Any]]
    planned_implants: list[dict[str, Any]]
    labs: list[dict[str, Any]]
    team: dict[str, Any]
    last_synced: dict[str, datetime]


class CasePatientContextUpdate(BaseModel):
    context: PatientContext
    entered_by_role: Literal["receptionist", "nurse"]
