import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from backend.schemas import EventStatus


_NUMBER_PATTERN = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?")
_LATERALITY_PATTERN = re.compile(r"\b(?:left|right|bilateral)\b", re.IGNORECASE)
_IMPLANT_PATTERN = re.compile(r"\b(?:implant|component|baseplate|insert|prosthe\w*)\b", re.IGNORECASE)


def normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", normalized).split())


def event_fingerprint(event_type: str, description: str, payload: dict[str, Any]) -> str:
    normalized_payload = tuple(sorted((str(key), normalize_text(str(value))) for key, value in payload.items()))
    return f"{normalize_text(event_type)}|{normalize_text(description)}|{normalized_payload!r}"


def has_high_risk_fact(event_type: str, description: str, payload: dict[str, Any]) -> bool:
    evidence = f"{event_type} {description} {payload}"
    return bool(
        _NUMBER_PATTERN.search(evidence)
        or _LATERALITY_PATTERN.search(evidence)
        or _IMPLANT_PATTERN.search(evidence)
    )


def evaluate_event(
    event_type: str,
    description: str,
    confidence: float,
    payload: dict[str, Any],
    *,
    out_of_order: bool = False,
) -> tuple[EventStatus, bool, list[str]]:
    high_risk = has_high_risk_fact(event_type, description, payload)
    warnings = semantic_warnings(event_type, description, payload)
    if high_risk or out_of_order or warnings:
        return EventStatus.REVIEW_REQUIRED, False, warnings
    if confidence < 0.5:
        return EventStatus.SUPPRESSED, True, warnings
    if confidence <= 0.85:
        return EventStatus.REVIEW_REQUIRED, False, warnings
    return EventStatus.AI_OBSERVED, False, warnings


def semantic_warnings(event_type: str, description: str, payload: dict[str, Any]) -> list[str]:
    text = normalize_text(description)
    state = normalize_text(str(payload.get("state", "")))
    warnings: list[str] = []

    if event_type == "implant_scanned" and (
        state == "implanted" or re.search(r"\bimplanted\b", text)
    ):
        warnings.append("A barcode scan is evidence of scanning, not implantation.")
    if event_type == "implant_planned" and re.search(r"\bimplanted\b", text):
        warnings.append("A planned implant is not evidence that it was implanted.")
    if event_type == "medication_mentioned" and (
        state == "administered" or re.search(r"\badministered\b", text)
    ):
        warnings.append("A medication mention is not evidence of administration.")
    return warnings


def is_out_of_order(timestamp: datetime, previous_timestamp: datetime | None) -> bool:
    if previous_timestamp is None:
        return False
    timestamp = _as_utc(timestamp)
    previous_timestamp = _as_utc(previous_timestamp)
    return timestamp < previous_timestamp


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
