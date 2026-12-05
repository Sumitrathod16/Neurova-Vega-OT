import asyncio
import base64
import ipaddress
import json
import logging
import os
import math
import shutil
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from backend.case_workflow import initialize_case_storage, router as case_router


load_dotenv(Path(__file__).parent / ".env")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("neurova.live")

LOCAL_MODEL_URL = os.getenv("NEUROVA_LOCAL_MODEL_URL", "http://127.0.0.1:11434/api/chat").strip()
LOCAL_MODEL = os.getenv("NEUROVA_LOCAL_MODEL", "").strip()
VISION_MODEL = os.getenv("NEUROVA_VISION_MODEL", LOCAL_MODEL).strip()
CHAT_MODEL = os.getenv("NEUROVA_CHAT_MODEL", LOCAL_MODEL).strip()
DATA_DIR = Path(os.getenv("NEUROVA_DATA_DIR", Path(__file__).parent / "data")).resolve()
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_VIDEO_ANALYSIS_BYTES = 512 * 1024 * 1024
MAX_VIDEO_DURATION_SECONDS = 3600
MIN_FRAME_INTERVAL_SECONDS = 4
MAX_HASH_DISTANCE = 5
MAX_AUDIO_CHUNK_BYTES = 2 * 1024 * 1024
ASR_MODEL_PATH = os.getenv("NEUROVA_ASR_MODEL_PATH", "").strip()
PROCEDURE_STAGES = ("Preparation", "Approach", "Bone preparation", "Implantation", "Closure")
VIDEO_ANALYSIS_DIR = DATA_DIR / "video-analyses"
VIDEO_SEGMENT_SECONDS = 30
VIDEO_SAMPLE_INTERVAL_SECONDS = 8
_asr_model = None
_asr_model_lock = threading.Lock()

app = FastAPI(title="Neurova Live Capture API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH"],
    allow_headers=["Content-Type", "X-Filename"],
)
app.include_router(case_router)


@dataclass
class LiveSession:
    id: str
    directory: Path
    started_at: str
    mime_type: str = "video/webm"
    filename: str = "live-capture.webm"
    chunks_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    frame_queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    events: list[dict] = field(default_factory=list)
    last_frame_hash: int | None = None
    last_frame_submitted_at: float = 0
    chunk_index: int = 0
    agent_error: str | None = None
    worker: asyncio.Task | None = None
    ended: bool = False
    current_stage: str = "Preparation"
    audio_chunk_index: int = 0
    audio_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    events_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class VideoAnalysis:
    id: str
    directory: Path
    video_path: Path
    filename: str
    mime_type: str
    status: str = "queued"
    progress: int = 0
    duration_seconds: float = 0
    chunks: list[dict] = field(default_factory=list)
    overall_insight: str = ""
    error: str | None = None
    worker: asyncio.Task | None = None


sessions: dict[str, LiveSession] = {}
video_analyses: dict[str, VideoAnalysis] = {}


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    recent_observations: list[str] = Field(default_factory=list, max_length=10)


class StartSessionRequest(BaseModel):
    mime_type: str = Field(default="video/webm", max_length=80)
    filename: str = Field(default="live-capture.webm", min_length=1, max_length=120)


class StageMarkerRequest(BaseModel):
    stage: Literal["Preparation", "Approach", "Bone preparation", "Implantation", "Closure"]
    media_time_seconds: float = Field(ge=0, le=MAX_VIDEO_DURATION_SECONDS)


class ReviewRequest(BaseModel):
    status: Literal["verified", "rejected"]
    detail: str | None = Field(default=None, max_length=1000)


class StageSuggestionReviewRequest(BaseModel):
    status: Literal["confirmed", "rejected"]
    stage: Literal["Preparation", "Approach", "Bone preparation", "Implantation", "Closure"] | None = None


def _session_or_404(session_id: str) -> LiveSession:
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Live session not found.")
    return session


def _video_analysis_or_404(analysis_id: str) -> VideoAnalysis:
    analysis = video_analyses.get(analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Video analysis not found.")
    return analysis


async def _read_limited_body(request: Request, limit: int, label: str) -> bytes:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail=f"{label} exceeds the {limit // (1024 * 1024)} MB limit.")
        content.extend(chunk)
    return bytes(content)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_video_time(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds_part = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds_part:02d}"


def _perceptual_hash(image_bytes: bytes) -> int:
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise ValueError("Frame is not a valid image.")
    resized = cv2.resize(image, (32, 32), interpolation=cv2.INTER_AREA)
    low_frequency = cv2.dct(np.float32(resized))[:8, :8]
    median = float(np.median(low_frequency[1:, :]))
    bits = low_frequency > median
    value = 0
    for bit in bits.flat:
        value = (value << 1) | int(bit)
    return value


def _hash_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def _validate_local_model_url() -> None:
    parsed = urlsplit(LOCAL_MODEL_URL)
    if parsed.scheme != "http" or not parsed.hostname:
        raise RuntimeError("Local model URL must be an HTTP endpoint on loopback.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError("Credentials and query parameters are not allowed in the local model URL.")
    try:
        host_is_loopback = ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        host_is_loopback = parsed.hostname.lower() == "localhost"
    if not host_is_loopback:
        raise RuntimeError("This prototype only permits a loopback local model endpoint.")


def _local_model_request(
    prompt: str,
    image_bytes: bytes | list[bytes] | None = None,
    system_instruction: str | None = None,
    json_response: bool = False,
    model: str | None = None,
) -> str:
    model_name = (model or LOCAL_MODEL).strip()
    if not model_name:
        raise RuntimeError("No local model is configured. Set NEUROVA_VISION_MODEL and NEUROVA_CHAT_MODEL in backend/.env.")
    _validate_local_model_url()
    user_message: dict = {"role": "user", "content": prompt}
    if image_bytes is not None:
        images = image_bytes if isinstance(image_bytes, list) else [image_bytes]
        user_message["images"] = [base64.b64encode(image).decode("ascii") for image in images]
    body = {
        "model": model_name,
        "messages": [
            *([{"role": "system", "content": system_instruction}] if system_instruction else []),
            user_message,
        ],
        "stream": False,
        "options": {"temperature": 0.1},
    }
    if json_response:
        body["format"] = "json"
    request = urllib.request.Request(
        LOCAL_MODEL_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            message = f"Local model '{model_name}' was not found by the inference server."
        elif error.code == 400:
            message = "The local inference server rejected the model request."
        else:
            message = f"Local inference server returned HTTP {error.code}."
        raise RuntimeError(message) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(
            "The local inference server could not be reached. Start it and verify NEUROVA_LOCAL_MODEL_URL."
        ) from error

    try:
        return result["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as error:
        raise RuntimeError("The local inference server returned an empty or unsupported response.") from error


def _get_asr_model():
    global _asr_model
    if _asr_model is not None:
        return _asr_model
    if not ASR_MODEL_PATH:
        raise RuntimeError("Local speech recognition is not configured. Set NEUROVA_ASR_MODEL_PATH to a local Whisper model folder.")
    model_path = Path(ASR_MODEL_PATH).expanduser().resolve()
    if not model_path.is_dir():
        raise RuntimeError(f"The configured local speech model folder does not exist: {model_path}")
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise RuntimeError("Local speech recognition is unavailable. Install backend requirements, including faster-whisper.") from error
    with _asr_model_lock:
        if _asr_model is None:
            try:
                _asr_model = WhisperModel(
                    str(model_path),
                    device="cpu",
                    compute_type="int8",
                    local_files_only=True,
                )
            except Exception as error:
                raise RuntimeError("Could not load the configured local Whisper model.") from error
    return _asr_model


def _transcribe_audio_file(audio_path: Path) -> str:
    model = _get_asr_model()
    try:
        segments, _ = model.transcribe(
            str(audio_path),
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        return " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()
    except Exception as error:
        raise RuntimeError("Local speech transcription failed.") from error


async def _store_event(session: LiveSession, event: dict) -> dict:
    async with session.events_lock:
        event["index"] = len(session.events) + 1
        session.events.append(event)
        await asyncio.to_thread(
            _append_json_line,
            session.directory / "events.jsonl",
            event,
        )
    return event


async def _analyze_frame(session: LiveSession, item: dict) -> None:
    prompt = (
        "Review this single video frame. Return only JSON with keys needs_review "
        "(boolean) and observation (one short factual sentence). Set needs_review true "
        "only for a plainly visible, objective, documentation-relevant observation; "
        "otherwise return {\"needs_review\": false, \"observation\": \"\"}. Do not infer."
    )
    system_instruction = (
        "You are a visual documentation assistant observing a live operating-room video. "
        "Do not diagnose, assess anatomy, judge surgical correctness, recommend an action, "
        "or give procedural instructions. Describe only clearly visible facts. Uncertain "
        "observations must not be stated as facts."
    )
    raw = await asyncio.to_thread(
        _local_model_request,
        prompt,
        item["image"],
        system_instruction,
        True,
        model=VISION_MODEL,
    )
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError("The local model returned invalid observation JSON.") from error

    observation = result.get("observation")
    if result.get("needs_review") is not True or not isinstance(observation, str) or not observation.strip():
        return

    event_id = str(uuid.uuid4())
    evidence_path = session.directory / "evidence" / f"{event_id}.jpg"
    await asyncio.to_thread(evidence_path.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(evidence_path.write_bytes, item["image"])
    event = {
        "id": event_id,
        "sessionId": session.id,
        "time": (
            _format_video_time(item["media_time_seconds"])
            if item.get("media_time_seconds") is not None
            else item["captured_at"]
        ),
        "mediaTimeSeconds": item.get("media_time_seconds"),
        "capturedAt": item["captured_at"],
        "title": "AI observation — clinician review",
        "detail": observation.strip()[:500],
        "type": "observation",
        "status": "pending",
        "source": f"{VISION_MODEL} · local video frame",
        "confidence": None,
        "needsReview": True,
        "evidenceUrl": f"/api/live-sessions/{session.id}/evidence/{event_id}",
        "stage": item.get("stage", session.current_stage),
    }
    await _store_event(session, event)


def _append_json_line(path: Path, value: dict) -> None:
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(value, ensure_ascii=False) + "\n")


async def _analysis_worker(session: LiveSession) -> None:
    while True:
        item = await session.frame_queue.get()
        if item is None:
            return
        try:
            await _analyze_frame(session, item)
            session.agent_error = None
        except RuntimeError as error:
            session.agent_error = str(error)
            logger.warning("Frame analysis failed for session %s: %s", session.id, error)
        except Exception:
            session.agent_error = "Frame analysis failed unexpectedly. Check the backend logs."
            logger.exception("Unexpected frame analysis failure for session %s", session.id)


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "agent_configured": bool(VISION_MODEL and CHAT_MODEL),
        "processing_mode": "local-only",
        "model": VISION_MODEL or None,
        "models": {
            "vision": VISION_MODEL or None,
            "chat": CHAT_MODEL or None,
        },
        "storage": "local",
    }


@app.get("/api/health/agent")
async def check_agent() -> dict:
    if not VISION_MODEL or not CHAT_MODEL:
        raise HTTPException(
            status_code=503,
            detail="Local models are not fully configured. Set NEUROVA_VISION_MODEL and NEUROVA_CHAT_MODEL, then start Ollama.",
        )
    try:
        for model_name in dict.fromkeys((VISION_MODEL, CHAT_MODEL)):
            response = await asyncio.to_thread(
                _local_model_request,
                "Reply with exactly: OK",
                model=model_name,
            )
            if not response:
                raise RuntimeError(f"Local model '{model_name}' returned an empty readiness response.")
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {
        "ready": True,
        "model": VISION_MODEL,
        "vision_model": VISION_MODEL,
        "chat_model": CHAT_MODEL,
        "check": "passed",
        "processing_mode": "local-only",
    }


@app.get("/api/health/speech")
async def check_speech() -> dict:
    try:
        await asyncio.to_thread(_get_asr_model)
    except RuntimeError as error:
        return {
            "ready": False,
            "processing_mode": "local-only",
            "model_path_configured": bool(ASR_MODEL_PATH),
            "detail": str(error),
        }
    return {
        "ready": True,
        "processing_mode": "local-only",
        "model_path_configured": True,
        "detail": None,
    }


@app.on_event("startup")
async def restore_saved_sessions() -> None:
    await asyncio.to_thread(initialize_case_storage)
    await asyncio.to_thread(DATA_DIR.mkdir, parents=True, exist_ok=True)
    for directory in DATA_DIR.iterdir():
        if not directory.is_dir():
            continue
        try:
            session_id = str(uuid.UUID(directory.name))
            metadata = json.loads((directory / "session.json").read_text(encoding="utf-8"))
            events_path = directory / "events.jsonl"
            events = [
                json.loads(line)
                for line in events_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ] if events_path.exists() else []
            reviews_path = directory / "reviews.jsonl"
            if reviews_path.exists():
                for line in reviews_path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    review = json.loads(line)
                    event = next((item for item in events if item["id"] == review["event_id"]), None)
                    if event:
                        event["status"] = review["status"]
                        if review.get("detail") is not None:
                            event["detail"] = review["detail"]
            stage_reviews_path = directory / "stage-reviews.jsonl"
            if stage_reviews_path.exists():
                for line in stage_reviews_path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    review = json.loads(line)
                    event = next((item for item in events if item["id"] == review["event_id"]), None)
                    if event:
                        event["stage_review"] = review
            sessions[session_id] = LiveSession(
                id=session_id,
                directory=directory,
                started_at=metadata["started_at"],
                mime_type=metadata.get("mime_type", "video/webm"),
                filename=metadata.get("filename", "live-capture.webm"),
                events=events,
                ended=True,
                current_stage=metadata.get("current_stage", "Preparation"),
            )
        except (ValueError, KeyError, json.JSONDecodeError, OSError) as error:
            logger.warning("Skipping unreadable saved session at %s: %s", directory, error)


@app.post("/api/live-sessions")
async def create_live_session(body: StartSessionRequest) -> dict:
    if not VISION_MODEL or not CHAT_MODEL:
        raise HTTPException(
            status_code=503,
            detail="Live agent is not configured. Set NEUROVA_VISION_MODEL and NEUROVA_CHAT_MODEL, then start Ollama.",
        )
    mime_type = body.mime_type.split(";", maxsplit=1)[0].strip().lower()
    if mime_type not in {"video/webm", "video/mp4"}:
        raise HTTPException(status_code=415, detail="Only WebM and MP4 recordings are supported.")
    extension = "mp4" if mime_type == "video/mp4" else "webm"
    filename = Path(body.filename).name[:120]
    if Path(filename).suffix.lower() not in {".mp4", ".webm"}:
        filename = f"{Path(filename).stem or 'video'}.{extension}"
    session_id = str(uuid.uuid4())
    directory = DATA_DIR / session_id
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    session = LiveSession(
        id=session_id,
        directory=directory,
        started_at=_now(),
        mime_type=mime_type,
        filename=filename,
    )
    await asyncio.to_thread(
        (directory / "session.json").write_text,
        json.dumps({
            "started_at": session.started_at,
            "ended_at": None,
            "mime_type": mime_type,
            "filename": filename,
            "current_stage": session.current_stage,
        }),
        encoding="utf-8",
    )
    await asyncio.to_thread(
        _append_json_line,
        directory / "stages.jsonl",
        {
            "stage": session.current_stage,
            "media_time_seconds": 0,
            "marked_at": session.started_at,
            "source": "initial stage",
        },
    )
    session.worker = asyncio.create_task(_analysis_worker(session))
    sessions[session_id] = session
    return {
        "session_id": session_id,
        "started_at": session.started_at,
        "model": VISION_MODEL,
        "vision_model": VISION_MODEL,
        "chat_model": CHAT_MODEL,
        "filename": filename,
    }


@app.post("/api/live-sessions/{session_id}/chunks")
async def upload_recording_chunk(
    session_id: str,
    sequence: int,
    request: Request,
    stage: str = "Preparation",
    media_time_seconds: float = 0,
) -> dict:
    session = _session_or_404(session_id)
    if session.ended:
        raise HTTPException(status_code=409, detail="Recording session has ended.")
    if sequence < 0:
        raise HTTPException(status_code=400, detail="Chunk sequence must not be negative.")
    if stage not in PROCEDURE_STAGES:
        raise HTTPException(status_code=400, detail="Unknown procedure stage.")
    if not math.isfinite(media_time_seconds) or not 0 <= media_time_seconds <= MAX_VIDEO_DURATION_SECONDS:
        raise HTTPException(status_code=400, detail="Chunk timestamp must be between 0 and 3600 seconds.")
    chunk = await _read_limited_body(request, MAX_CHUNK_BYTES, "Recording chunk")
    if not chunk:
        raise HTTPException(status_code=400, detail="Recording chunk is empty.")

    async with session.chunks_lock:
        if sequence != session.chunk_index:
            raise HTTPException(status_code=409, detail="Recording chunks arrived out of order.")
        recording_path = session.directory / f"recording.{'mp4' if session.mime_type == 'video/mp4' else 'webm'}"
        byte_offset = recording_path.stat().st_size if recording_path.exists() else 0
        await asyncio.to_thread(
            _append_bytes,
            recording_path,
            chunk,
        )
        await asyncio.to_thread(
            _append_json_line,
            session.directory / "segments.jsonl",
            {
                "sequence": sequence,
                "stage": stage,
                "media_time_seconds": media_time_seconds,
                "byte_offset": byte_offset,
                "byte_length": len(chunk),
                "recorded_at": _now(),
            },
        )
        session.chunk_index += 1
    return {"saved": True, "sequence": sequence, "stage": stage}


@app.post("/api/live-sessions/{session_id}/stage")
async def mark_procedure_stage(session_id: str, body: StageMarkerRequest) -> dict:
    session = _session_or_404(session_id)
    if session.ended:
        raise HTTPException(status_code=409, detail="Recording session has ended.")
    marker = {
        "stage": body.stage,
        "media_time_seconds": body.media_time_seconds,
        "marked_at": _now(),
        "source": "clinician stage marker",
    }
    session.current_stage = body.stage
    await asyncio.to_thread(
        _append_json_line,
        session.directory / "stages.jsonl",
        marker,
    )
    await asyncio.to_thread(
        (session.directory / "session.json").write_text,
        json.dumps({
            "started_at": session.started_at,
            "ended_at": None,
            "mime_type": session.mime_type,
            "filename": session.filename,
            "current_stage": session.current_stage,
        }),
        encoding="utf-8",
    )
    return marker


@app.post("/api/live-sessions/{session_id}/audio")
async def submit_audio_chunk(
    session_id: str,
    sequence: int,
    request: Request,
    captured_at: str,
    media_time_seconds: float,
    stage: str,
) -> dict:
    session = _session_or_404(session_id)
    if session.ended:
        raise HTTPException(status_code=409, detail="Recording session has ended.")
    if sequence < 0:
        raise HTTPException(status_code=400, detail="Audio sequence must not be negative.")
    if request.headers.get("content-type", "").split(";")[0].strip() != "audio/wav":
        raise HTTPException(status_code=415, detail="Audio chunks must be WAV.")
    if stage not in PROCEDURE_STAGES:
        raise HTTPException(status_code=400, detail="Unknown procedure stage.")
    if not math.isfinite(media_time_seconds) or not 0 <= media_time_seconds <= MAX_VIDEO_DURATION_SECONDS:
        raise HTTPException(status_code=400, detail="Audio timestamp must be between 0 and 3600 seconds.")
    try:
        datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Audio timestamp must be ISO 8601.") from error
    audio = await _read_limited_body(request, MAX_AUDIO_CHUNK_BYTES, "Audio chunk")
    if not audio:
        raise HTTPException(status_code=400, detail="Audio chunk is empty.")
    if not ASR_MODEL_PATH:
        raise HTTPException(status_code=503, detail="Local speech recognition is not configured.")

    async with session.audio_lock:
        if sequence != session.audio_chunk_index:
            raise HTTPException(status_code=409, detail="Audio chunks arrived out of order.")
        audio_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                suffix=".wav",
                prefix="audio-",
                dir=session.directory,
                delete=False,
            ) as audio_file:
                audio_file.write(audio)
                audio_path = Path(audio_file.name)
            transcript = await asyncio.to_thread(_transcribe_audio_file, audio_path)
        except RuntimeError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        finally:
            if audio_path is not None:
                try:
                    audio_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not remove temporary audio chunk for session %s", session.id)
        session.audio_chunk_index += 1

    if not transcript:
        return {"transcript": "", "event": None}

    event = await _store_event(session, {
        "id": str(uuid.uuid4()),
        "sessionId": session.id,
        "time": _format_video_time(media_time_seconds),
        "mediaTimeSeconds": media_time_seconds,
        "capturedAt": captured_at,
        "title": "Speech transcript · clinician review",
        "detail": transcript[:1000],
        "type": "observation",
        "status": "pending",
        "source": "Local Whisper · room audio",
        "confidence": None,
        "needsReview": True,
        "stage": stage,
    })
    return {"transcript": transcript, "event": event}


def _append_bytes(path: Path, content: bytes) -> None:
    with path.open("ab") as file:
        file.write(content)


@app.post("/api/live-sessions/{session_id}/frames")
async def submit_frame(
    session_id: str,
    captured_at: str,
    request: Request,
    media_time_seconds: float | None = None,
    stage: str = "Preparation",
) -> dict:
    session = _session_or_404(session_id)
    if session.ended:
        raise HTTPException(status_code=409, detail="Analysis session has ended.")
    frame = await _read_limited_body(request, MAX_FRAME_BYTES, "Frame")
    if not frame:
        raise HTTPException(status_code=400, detail="Frame is empty.")
    if request.headers.get("content-type", "").split(";")[0].strip() != "image/jpeg":
        raise HTTPException(status_code=415, detail="Frames must be JPEG images.")
    try:
        datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Frame timestamp must be ISO 8601.") from error
    if media_time_seconds is not None and (
        not math.isfinite(media_time_seconds) or media_time_seconds < 0
    ):
        raise HTTPException(status_code=400, detail="Video timestamp must be a non-negative number.")
    if stage not in PROCEDURE_STAGES:
        raise HTTPException(status_code=400, detail="Unknown procedure stage.")
    try:
        frame_hash = await asyncio.to_thread(_perceptual_hash, frame)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    now = asyncio.get_running_loop().time()
    if session.last_frame_hash is not None:
        if _hash_distance(frame_hash, session.last_frame_hash) <= MAX_HASH_DISTANCE:
            return {"queued": False, "reason": "duplicate_frame"}
    if now - session.last_frame_submitted_at < MIN_FRAME_INTERVAL_SECONDS:
        return {"queued": False, "reason": "rate_limited"}
    if session.frame_queue.full():
        return {"queued": False, "reason": "analysis_busy"}

    session.last_frame_hash = frame_hash
    session.last_frame_submitted_at = now
    session.frame_queue.put_nowait({
        "image": frame,
        "captured_at": captured_at,
        "media_time_seconds": media_time_seconds,
        "stage": stage,
    })
    return {"queued": True}


@app.get("/api/live-sessions/{session_id}/events")
async def get_live_events(session_id: str, after: int = 0) -> dict:
    session = _session_or_404(session_id)
    return {
        "events": [event for event in session.events if event["index"] > after],
        "stages": [
            json.loads(line)
            for line in (session.directory / "stages.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ] if (session.directory / "stages.jsonl").exists() else [],
        "agent_error": session.agent_error,
    }


@app.patch("/api/live-sessions/{session_id}/events/{event_id}")
async def review_live_event(session_id: str, event_id: str, body: ReviewRequest) -> dict:
    session = _session_or_404(session_id)
    event = next((item for item in session.events if item["id"] == event_id), None)
    if event is None:
        raise HTTPException(status_code=404, detail="Evidence item not found.")
    event["status"] = body.status
    if body.detail is not None:
        event["detail"] = body.detail
    review_record = {
        "event_id": event_id,
        "status": body.status,
        "detail": body.detail,
        "reviewed_at": _now(),
    }
    await asyncio.to_thread(_append_json_line, session.directory / "reviews.jsonl", review_record)
    return {"event": event}


@app.get("/api/live-sessions/{session_id}/evidence/{event_id}")
async def get_evidence(session_id: str, event_id: str) -> FileResponse:
    session = _session_or_404(session_id)
    event = next((item for item in session.events if item["id"] == event_id), None)
    if event is None:
        raise HTTPException(status_code=404, detail="Evidence item not found.")
    return FileResponse(session.directory / "evidence" / f"{event_id}.jpg", media_type="image/jpeg")


@app.get("/api/live-sessions/{session_id}/recording")
async def get_recording(session_id: str) -> FileResponse:
    session = _session_or_404(session_id)
    extension = "mp4" if session.mime_type == "video/mp4" else "webm"
    path = session.directory / f"recording.{extension}"
    if not path.exists():
        raise HTTPException(status_code=404, detail="No recording chunks have been saved.")
    return FileResponse(path, media_type=session.mime_type, filename=session.filename or f"neurova-{session_id}.{extension}")


@app.get("/api/live-sessions/{session_id}/segments")
async def get_recording_segments(session_id: str) -> dict:
    session = _session_or_404(session_id)
    segments_path = session.directory / "segments.jsonl"
    stages_path = session.directory / "stages.jsonl"
    read_json_lines = lambda path: [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ] if path.exists() else []
    segments, stages = await asyncio.gather(
        asyncio.to_thread(read_json_lines, segments_path),
        asyncio.to_thread(read_json_lines, stages_path),
    )
    metadata = json.loads((session.directory / "session.json").read_text(encoding="utf-8"))
    duration = 0.0
    if metadata.get("ended_at"):
        start = datetime.fromisoformat(metadata["started_at"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(metadata["ended_at"].replace("Z", "+00:00"))
        duration = max(0.0, (end - start).total_seconds())
    duration = max(
        duration,
        max((float(item.get("media_time_seconds", 0)) for item in segments), default=0.0),
        max((float(item.get("media_time_seconds", 0)) for item in stages), default=0.0),
    )
    marker_by_time = {
        float(marker["media_time_seconds"]): marker
        for marker in stages
        if marker.get("stage") in PROCEDURE_STAGES
    }
    if 0.0 not in marker_by_time:
        marker_by_time[0.0] = {
            "stage": "Preparation",
            "media_time_seconds": 0.0,
            "source": "default stage",
        }
    ordered_markers = [marker_by_time[offset] for offset in sorted(marker_by_time)]
    stage_chunks = []
    for index, marker in enumerate(ordered_markers):
        start_seconds = float(marker["media_time_seconds"])
        end_seconds = (
            float(ordered_markers[index + 1]["media_time_seconds"])
            if index + 1 < len(ordered_markers)
            else duration
        )
        if end_seconds <= start_seconds and duration > 0:
            continue
        media_parts = [
            item for item in segments
            if start_seconds <= float(item.get("media_time_seconds", 0)) <= end_seconds
        ]
        cues = []
        for event in session.events:
            offset = event.get("mediaTimeSeconds")
            source = str(event.get("source", "")).casefold()
            if offset is None or not start_seconds <= float(offset) <= end_seconds or "video frame" not in source:
                continue
            suggested_stage = _suggested_stage_for_observation(event)
            if suggested_stage is None:
                continue
            review = event.get("stage_review", {})
            cues.append({
                "event_id": event["id"],
                "media_time_seconds": float(offset),
                "detail": event["detail"],
                "suggested_stage": suggested_stage,
                "review_status": review.get("status", "pending"),
                "confirmed_stage": review.get("stage"),
            })
        stage_chunks.append({
            "index": index,
            "stage": marker["stage"],
            "start_seconds": start_seconds,
            "end_seconds": end_seconds,
            "marker_source": marker.get("source", "stage marker"),
            "media_parts": media_parts,
            "suggestions": cues,
        })
    return {
        "duration_seconds": duration,
        "segments": segments,
        "stages": stages,
        "stage_chunks": stage_chunks,
    }


def _suggested_stage_for_observation(event: dict) -> str | None:
    text = f"{event.get('title', '')} {event.get('detail', '')}".casefold()
    if "incision" in text or "approach" in text:
        return "Approach"
    if "bone preparation" in text or "bone prep" in text:
        return "Bone preparation"
    if "implant" in text or "component" in text:
        return "Implantation"
    if "closure" in text or "suture" in text:
        return "Closure"
    if "anaesthesia" in text or "anesthesia" in text or "tourniquet" in text:
        return "Preparation"
    return None


@app.post("/api/live-sessions/{session_id}/events/{event_id}/stage-review")
async def review_suggested_stage(
    session_id: str,
    event_id: str,
    body: StageSuggestionReviewRequest,
) -> dict:
    session = _session_or_404(session_id)
    event = next((item for item in session.events if item["id"] == event_id), None)
    if (
        event is None
        or event.get("mediaTimeSeconds") is None
        or "video frame" not in str(event.get("source", "")).casefold()
    ):
        raise HTTPException(status_code=404, detail="Timestamped video observation not found.")
    if _suggested_stage_for_observation(event) is None:
        raise HTTPException(status_code=409, detail="No stage suggestion is available for this observation.")
    if body.status == "confirmed" and body.stage is None:
        raise HTTPException(status_code=422, detail="Choose a stage to confirm the suggestion.")
    review = {
        "event_id": event_id,
        "status": body.status,
        "stage": body.stage if body.status == "confirmed" else None,
        "reviewed_at": _now(),
    }
    event["stage_review"] = review
    await asyncio.to_thread(
        _append_json_line,
        session.directory / "stage-reviews.jsonl",
        review,
    )
    return {"review": review, "event_id": event_id}


@app.post("/api/live-sessions/{session_id}/stop")
async def stop_live_session(session_id: str) -> dict:
    session = _session_or_404(session_id)
    if not session.ended:
        session.ended = True
        await asyncio.to_thread(
            (session.directory / "session.json").write_text,
            json.dumps({
                "started_at": session.started_at,
                "ended_at": _now(),
                "mime_type": session.mime_type,
                "filename": session.filename,
                "current_stage": session.current_stage,
            }),
            encoding="utf-8",
        )
        await session.frame_queue.put(None)
        if session.worker:
            try:
                await asyncio.wait_for(session.worker, timeout=32)
            except asyncio.TimeoutError:
                logger.warning("Analysis worker did not stop in time for session %s", session.id)
    extension = "mp4" if session.mime_type == "video/mp4" else "webm"
    recording_path = session.directory / f"recording.{extension}"
    return {
        "stopped": True,
        "recording_saved": recording_path.exists(),
        "recording_url": f"/api/live-sessions/{session.id}/recording" if recording_path.exists() else None,
        "evidence_count": len(session.events),
        "segment_count": session.chunk_index,
    }


@app.post("/api/live-sessions/{session_id}/chat")
async def chat(session_id: str, body: ChatRequest) -> dict:
    session = _session_or_404(session_id)
    observations = "\n".join(f"- {item[:300]}" for item in body.recent_observations)
    prompt = (
        f"Unconfirmed video observations:\n{observations or '- None'}\n\n"
        f"Clinician question: {body.question.strip()}"
    )
    try:
        answer = await asyncio.to_thread(
            _local_model_request,
            prompt,
            None,
            (
                "You are a documentation assistant for a surgical team. Do not diagnose, "
                "prescribe, recommend treatment, provide surgical instructions, or infer "
                "facts not present in the supplied context. Answer briefly from the supplied "
                "observations. If information is unavailable, say so and ask the clinician "
                "to verify. AI observations are unconfirmed and must never be presented as facts."
            ),
            model=CHAT_MODEL,
        )
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    if not answer:
        raise HTTPException(status_code=502, detail="The local model returned an empty chat response.")
    return {"answer": answer, "model": CHAT_MODEL}