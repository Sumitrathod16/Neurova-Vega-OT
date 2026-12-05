import asyncio
import base64
import json
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from starlette.requests import Request

from backend import main


def request_with_body(content_type: str, body: bytes) -> Request:
    sent = False

    async def receive() -> dict:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/test",
        "raw_path": b"/test",
        "query_string": b"",
        "headers": [(b"content-type", content_type.encode("ascii"))],
        "server": ("test", 80),
        "client": ("test", 1234),
    }
    return Request(scope, receive)


class LivePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.session_id = str(uuid.uuid4())
        self.directory = Path(self.temp_dir.name) / self.session_id
        self.directory.mkdir()
        self.session = main.LiveSession(
            id=self.session_id,
            directory=self.directory,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        main.sessions[self.session_id] = self.session

    async def asyncTearDown(self) -> None:
        main.sessions.pop(self.session_id, None)
        if self.session.worker and not self.session.worker.done():
            self.session.worker.cancel()
            await asyncio.gather(self.session.worker, return_exceptions=True)
        self.temp_dir.cleanup()

    async def test_intake_and_report_upload_preflight_is_allowed(self) -> None:
        messages = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "OPTIONS",
            "scheme": "http",
            "path": "/cases/ORB-DEMO-003/context",
            "raw_path": b"/cases/ORB-DEMO-003/context",
            "query_string": b"",
            "headers": [
                (b"origin", b"http://127.0.0.1:5173"),
                (b"access-control-request-method", b"PUT"),
                (b"access-control-request-headers", b"content-type,x-filename"),
            ],
            "server": ("127.0.0.1", 8000),
            "client": ("127.0.0.1", 1234),
        }

        async def receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:
            messages.append(message)

        await main.app(scope, receive, send)

        response = next(message for message in messages if message["type"] == "http.response.start")
        headers = dict(response["headers"])
        self.assertEqual(response["status"], 200)
        self.assertIn(b"PUT", headers[b"access-control-allow-methods"])
        self.assertIn(b"x-filename", headers[b"access-control-allow-headers"].lower())

    async def test_recording_chunks_are_ordered_and_persisted(self) -> None:
        first = await main.upload_recording_chunk(
            self.session_id,
            0,
            request_with_body("application/octet-stream", b"first"),
            stage="Approach",
            media_time_seconds=8.5,
        )
        second = await main.upload_recording_chunk(
            self.session_id,
            1,
            request_with_body("application/octet-stream", b"second"),
        )

        self.assertTrue(first["saved"])
        self.assertTrue(second["saved"])
        self.assertEqual((self.directory / "recording.webm").read_bytes(), b"firstsecond")
        segment = json.loads((self.directory / "segments.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(segment["stage"], "Approach")
        self.assertEqual(segment["media_time_seconds"], 8.5)
        self.assertEqual(segment["byte_offset"], 0)

        with self.assertRaises(main.HTTPException) as error:
            await main.upload_recording_chunk(
                self.session_id,
                3,
                request_with_body("application/octet-stream", b"out-of-order"),
            )
        self.assertEqual(error.exception.status_code, 409)

    async def test_stage_markers_are_timestamped_and_persisted(self) -> None:
        result = await main.mark_procedure_stage(
            self.session_id,
            main.StageMarkerRequest(stage="Implantation", media_time_seconds=42.25),
        )

        self.assertEqual(result["stage"], "Implantation")
        self.assertEqual(self.session.current_stage, "Implantation")
        saved = json.loads((self.directory / "stages.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(saved["media_time_seconds"], 42.25)

    async def test_post_operation_chunks_and_stage_suggestions_require_review(self) -> None:
        started = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
        ended = datetime(2026, 12, 5, 9, 0, 10, tzinfo=timezone.utc)
        (self.directory / "session.json").write_text(json.dumps({
            "started_at": started.isoformat(),
            "ended_at": ended.isoformat(),
            "mime_type": "video/webm",
            "filename": "synthetic.webm",
            "current_stage": "Approach",
        }), encoding="utf-8")
        (self.directory / "stages.jsonl").write_text(
            "\n".join(json.dumps(item) for item in [
                {"stage": "Preparation", "media_time_seconds": 0, "source": "initial stage"},
                {"stage": "Approach", "media_time_seconds": 3, "source": "clinician stage marker"},
            ]),
            encoding="utf-8",
        )
        (self.directory / "segments.jsonl").write_text(
            "\n".join(json.dumps(item) for item in [
                {"sequence": 0, "stage": "Preparation", "media_time_seconds": 2, "byte_offset": 0, "byte_length": 10},
                {"sequence": 1, "stage": "Approach", "media_time_seconds": 5, "byte_offset": 10, "byte_length": 12},
            ]),
            encoding="utf-8",
        )
        self.session.events.append({
            "id": "cue-1",
            "title": "AI observation — clinician review",
            "detail": "A midline incision is visible.",
            "type": "observation",
            "mediaTimeSeconds": 4.0,
            "source": "moondream · local video frame",
        })

        result = await main.get_recording_segments(self.session_id)
        self.assertEqual([chunk["stage"] for chunk in result["stage_chunks"]], ["Preparation", "Approach"])
        cue = result["stage_chunks"][1]["suggestions"][0]
        self.assertEqual(cue["suggested_stage"], "Approach")
        self.assertEqual(cue["review_status"], "pending")

        reviewed = await main.review_suggested_stage(
            self.session_id,
            "cue-1",
            main.StageSuggestionReviewRequest(status="confirmed", stage="Approach"),
        )
        self.assertEqual(reviewed["review"]["status"], "confirmed")
        reviewed_chunks = await main.get_recording_segments(self.session_id)
        self.assertEqual(
            reviewed_chunks["stage_chunks"][1]["suggestions"][0]["confirmed_stage"],
            "Approach",
        )

    async def test_audio_transcript_is_saved_pending_with_stage_and_time(self) -> None:
        with (
            mock.patch.object(main, "ASR_MODEL_PATH", "local-model"),
            mock.patch.object(main, "_transcribe_audio_file", return_value="Vega, note the team confirmation."),
        ):
            result = await main.submit_audio_chunk(
                self.session_id,
                0,
                request_with_body("audio/wav", b"wav-data"),
                captured_at="2026-12-04T00:00:08+00:00",
                media_time_seconds=8,
                stage="Approach",
            )

        self.assertEqual(result["transcript"], "Vega, note the team confirmation.")
        self.assertEqual(result["event"]["status"], "pending")
        self.assertEqual(result["event"]["stage"], "Approach")
        self.assertEqual(result["event"]["mediaTimeSeconds"], 8)
        self.assertEqual(len(self.session.events), 1)
        self.assertFalse(any(path.name.startswith("audio-") for path in self.directory.iterdir()))

        with mock.patch.object(main, "ASR_MODEL_PATH", "local-model"), mock.patch.object(
            main, "_transcribe_audio_file", return_value="out of sequence",
        ):
            with self.assertRaises(main.HTTPException) as error:
                await main.submit_audio_chunk(
                    self.session_id,
                    2,
                    request_with_body("audio/wav", b"wav-data"),
                    captured_at="2026-12-04T00:00:16+00:00",
                    media_time_seconds=16,
                    stage="Approach",
                )
        self.assertEqual(error.exception.status_code, 409)

    async def test_mp4_chunks_are_saved_with_mp4_extension(self) -> None:
        self.session.mime_type = "video/mp4"

        result = await main.upload_recording_chunk(
            self.session_id,
            0,
            request_with_body("application/octet-stream", b"mp4-data"),
        )

        self.assertTrue(result["saved"])
        self.assertEqual((self.directory / "recording.mp4").read_bytes(), b"mp4-data")
        self.assertFalse((self.directory / "recording.webm").exists())

    async def test_agent_readiness_checks_both_local_models(self) -> None:
        with (
            mock.patch.object(main, "VISION_MODEL", "test-vision-model"),
            mock.patch.object(main, "CHAT_MODEL", "test-chat-model"),
            mock.patch.object(main, "_local_model_request", side_effect=["OK", "OK"]) as request,
        ):
            result = await main.check_agent()

        self.assertTrue(result["ready"])
        self.assertEqual(result["processing_mode"], "local-only")
        self.assertEqual(result["vision_model"], "test-vision-model")
        self.assertEqual(result["chat_model"], "test-chat-model")
        request.assert_has_calls([
            mock.call("Reply with exactly: OK", model="test-vision-model"),
            mock.call("Reply with exactly: OK", model="test-chat-model"),
        ])

    async def test_agent_readiness_reports_missing_local_model(self) -> None:
        with (
            mock.patch.object(main, "VISION_MODEL", ""),
            mock.patch.object(main, "CHAT_MODEL", ""),
        ):
            with self.assertRaises(main.HTTPException) as error:
                await main.check_agent()

        self.assertEqual(error.exception.status_code, 503)
        self.assertIn("NEUROVA_VISION_MODEL", error.exception.detail)

    async def test_chat_uses_configured_local_chat_model(self) -> None:
        with (
            mock.patch.object(main, "CHAT_MODEL", "test-chat-model"),
            mock.patch.object(main, "_local_model_request", return_value="Please verify with the chart.") as request,
        ):
            result = await main.chat(
                self.session_id,
                main.ChatRequest(question="What was documented?"),
            )

        self.assertEqual(result["model"], "test-chat-model")
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["model"], "test-chat-model")

    async def test_speech_readiness_reports_missing_local_model(self) -> None:
        with mock.patch.object(
            main,
            "_get_asr_model",
            side_effect=RuntimeError("Set NEUROVA_ASR_MODEL_PATH."),
        ):
            result = await main.check_speech()

        self.assertFalse(result["ready"])
        self.assertEqual(result["processing_mode"], "local-only")
        self.assertIn("NEUROVA_ASR_MODEL_PATH", result["detail"])

    async def test_non_loopback_model_endpoint_is_rejected(self) -> None:
        with mock.patch.object(main, "LOCAL_MODEL", "test-model"), mock.patch.object(
            main,
            "LOCAL_MODEL_URL",
            "https://example.com/api/chat",
        ):
            with self.assertRaises(RuntimeError) as error:
                main._local_model_request("test")

        self.assertIn("loopback", str(error.exception))

    async def test_local_model_request_uses_loopback_ollama_schema(self) -> None:
        class OllamaHandler(BaseHTTPRequestHandler):
            payload = None

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                OllamaHandler.payload = json.loads(self.rfile.read(length))
                response = json.dumps({"message": {"content": "OK"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, _format, *_args):
                return None

        image = b"synthetic-image"
        server = ThreadingHTTPServer(("127.0.0.1", 0), OllamaHandler)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            with (
                mock.patch.object(main, "LOCAL_MODEL", "test-vision-model"),
                mock.patch.object(
                    main,
                    "LOCAL_MODEL_URL",
                    f"http://127.0.0.1:{server.server_port}/api/chat",
                ),
            ):
                result = main._local_model_request(
                    "Describe this synthetic frame.",
                    image,
                    "System rules.",
                    True,
                    model="test-vision-model",
                )
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join()

        self.assertEqual(result, "OK")
        body = OllamaHandler.payload
        self.assertEqual(body["model"], "test-vision-model")
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(body["messages"][1]["images"], [base64.b64encode(image).decode("ascii")])
        self.assertEqual(body["format"], "json")

    async def test_duplicate_frames_are_skipped_and_flagged_evidence_is_saved(self) -> None:
        _, encoded = cv2.imencode(".jpg", np.full((80, 120, 3), 90, dtype=np.uint8))
        frame = encoded.tobytes()
        self.session.worker = asyncio.create_task(main._analysis_worker(self.session))
        with (
            mock.patch.object(main, "VISION_MODEL", "test-vision-model"),
            mock.patch.object(
                main,
                "_local_model_request",
                return_value=json.dumps({"needs_review": True, "observation": "A visible object needs confirmation."}),
            ),
        ):
            queued = await main.submit_frame(
                self.session_id,
                "2026-12-04T00:00:00+00:00",
                request_with_body("image/jpeg", frame),
                media_time_seconds=123.456,
            )
            duplicate = await main.submit_frame(
                self.session_id,
                "2026-12-04T00:00:02+00:00",
                request_with_body("image/jpeg", frame),
            )
            await main.stop_live_session(self.session_id)

        self.assertTrue(queued["queued"])
        self.assertEqual(duplicate["reason"], "duplicate_frame")
        self.assertEqual(len(self.session.events), 1)
        self.assertEqual(self.session.events[0]["time"], "00:02:03")
        self.assertEqual(self.session.events[0]["mediaTimeSeconds"], 123.456)
        evidence = self.directory / "evidence" / f"{self.session.events[0]['id']}.jpg"
        self.assertEqual(evidence.read_bytes(), frame)
        self.assertEqual(self.session.events[0]["status"], "pending")
        self.assertTrue((self.directory / "events.jsonl").exists())

        reviewed = await main.review_live_event(
            self.session_id,
            self.session.events[0]["id"],
            main.ReviewRequest(status="verified", detail="Clinician-confirmed observation."),
        )
        self.assertEqual(reviewed["event"]["status"], "verified")

        with mock.patch.object(main, "DATA_DIR", Path(self.temp_dir.name)):
            await main.restore_saved_sessions()
        restored = main.sessions[self.session_id]
        self.assertEqual(restored.events[0]["status"], "verified")
        self.assertEqual(restored.events[0]["detail"], "Clinician-confirmed observation.")
        self.assertTrue(evidence.exists())


if __name__ == "__main__":
    unittest.main()