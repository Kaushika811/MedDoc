import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

# Ensure `app` is importable when running from repo root or backend/
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.main import app
from app.models import TranscriptLine
from app.services import transcription
from app.store import store


def _make_fake_sarvam_module(job_factory):
    """Build a fake `sarvamai` module so tests never make network calls."""
    mod = types.ModuleType("sarvamai")

    class FakeSarvamAI:
        def __init__(self, *, api_subscription_key: str):
            self.api_subscription_key = api_subscription_key
            self.speech_to_text_job = MagicMock()
            self.speech_to_text_job.create_job.side_effect = job_factory

    mod.SarvamAI = FakeSarvamAI
    return mod


class TestTranscriptionService(unittest.TestCase):
    def setUp(self):
        transcription._whisper_model = None

    def test_default_whisper_provider_preserves_existing_behavior(self):
        fake_model = MagicMock()
        fake_model.transcribe.return_value = {
            "segments": [
                {"start": 5.0, "text": "I have chest pain."},
                {"start": 70.0, "text": "Checking blood pressure now."},
            ]
        }
        fake_whisper = types.ModuleType("whisper")
        fake_whisper.load_model = MagicMock(return_value=fake_model)

        with (
            patch.object(settings, "transcription_provider", "whisper"),
            patch.dict(sys.modules, {"whisper": fake_whisper}),
            patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False),
            self.assertLogs(transcription.logger, level="INFO") as log_ctx,
        ):
            lines = transcription.transcribe_audio_bytes(b"audio-bytes", model_name="base")

        self.assertTrue(any("Transcription provider selected: whisper (model=base)" in m for m in log_ctx.output))

        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].id, 1)
        self.assertEqual(lines[0].timestamp, "00:05")
        self.assertEqual(lines[0].speaker, "Patient")
        self.assertEqual(lines[1].id, 2)
        self.assertEqual(lines[1].timestamp, "01:10")
        self.assertEqual(lines[1].speaker, "Unknown")
        fake_model.transcribe.assert_called_once()
        self.assertEqual(fake_model.transcribe.call_args.kwargs["task"], "translate")

    def test_sarvam_provider_selection_and_lazy_whisper(self):
        captured_create_kwargs = {}
        captured_suffixes = []

        def make_job(**kwargs):
            captured_create_kwargs.update(kwargs)
            job = MagicMock()

            def upload_files(file_paths):
                captured_suffixes.append(Path(file_paths[0]).suffix)
                return True

            def download_outputs(output_dir):
                out_file = Path(output_dir) / "result.json"
                out_file.write_text(
                    json.dumps(
                        {
                            "diarized_transcript": {
                                "entries": [
                                    {
                                        "transcript": "I have severe headache.",
                                        "start_time_seconds": 3.2,
                                        "end_time_seconds": 6.0,
                                        "speaker_id": "0",
                                    },
                                    {
                                        "transcript": "How long has it lasted?",
                                        "start_time_seconds": 3665.0,
                                        "end_time_seconds": 3668.0,
                                        "speaker_id": "1",
                                    },
                                ]
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                return True

            job.upload_files.side_effect = upload_files
            job.is_failed.return_value = False
            job.download_outputs.side_effect = download_outputs
            return job

        fake_sarvam = _make_fake_sarvam_module(make_job)

        with (
            patch.object(settings, "transcription_provider", "sarvam"),
            patch.object(settings, "sarvam_api_key", "secret-test-key"),
            patch.object(settings, "sarvam_model", "saaras:v4"),
            patch.object(settings, "sarvam_mode", "translate"),
            patch.dict(sys.modules, {"sarvamai": fake_sarvam}),
            patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False),
            patch.object(transcription, "_get_whisper_model") as mock_whisper_loader,
            self.assertLogs(transcription.logger, level="INFO") as log_ctx,
        ):
            lines = transcription.transcribe_audio_bytes(b"ogg-bytes", filename_suffix=".ogg")

        joined_logs = "\n".join(log_ctx.output)
        self.assertIn("Transcription provider selected: sarvam (model=saaras:v4, mode=translate)", joined_logs)
        self.assertIn("Sarvam transcription succeeded (segments=2)", joined_logs)
        self.assertNotIn("secret-test-key", joined_logs)
        self.assertNotIn("severe headache", joined_logs)

        mock_whisper_loader.assert_not_called()
        self.assertIsNone(transcription._whisper_model)
        self.assertEqual(captured_suffixes, [".ogg"])
        self.assertEqual(captured_create_kwargs["model"], "saaras:v4")
        self.assertEqual(captured_create_kwargs["mode"], "translate")
        self.assertTrue(captured_create_kwargs["with_diarization"])
        self.assertEqual(captured_create_kwargs["timestamp_granularity"], "segment")

        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], TranscriptLine(id=1, text="I have severe headache.", speaker="Patient", timestamp="00:03"))
        # speaker_id="1" is NOT mapped to Doctor/Patient; ambiguous text stays Unknown
        self.assertEqual(lines[1], TranscriptLine(id=2, text="How long has it lasted?", speaker="Unknown", timestamp="01:01:05"))

    def test_sarvam_segments_fallback_and_unknown_speaker_preserved(self):
        payload = {
            "segments": [
                {"text": "Mild cough since yesterday.", "start": 12.0},
                {"text": "", "start": 15.0},
                {"text": "No fever reported.", "start": None},
            ]
        }
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            lines = transcription._parse_sarvam_output(payload)

        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], TranscriptLine(id=1, text="Mild cough since yesterday.", speaker="Unknown", timestamp="00:12"))
        self.assertEqual(lines[1], TranscriptLine(id=2, text="No fever reported.", speaker="Unknown", timestamp="00:00"))

    def test_sarvam_top_level_transcript_fallback(self):
        payload = {"transcript": "General malaise for two days."}
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}, clear=False):
            lines = transcription._parse_sarvam_output(payload)

        self.assertEqual(lines, [TranscriptLine(id=1, text="General malaise for two days.", speaker="Unknown", timestamp="00:00")])

    def test_sarvam_empty_valid_responses_return_empty_list(self):
        for payload in (
            {"diarized_transcript": {"entries": []}},
            {"segments": []},
            {"transcript": ""},
            {"diarized_transcript": {"entries": []}, "segments": [], "transcript": "   "},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(transcription._parse_sarvam_output(payload), [])

    def test_sarvam_malformed_responses_raise_value_error(self):
        for payload in (
            ["not", "a", "dict"],
            "raw string",
            {"unexpected": "shape"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    transcription._parse_sarvam_output(payload)

    def test_missing_api_key_does_not_fallback_to_whisper(self):
        with (
            patch.object(settings, "transcription_provider", "sarvam"),
            patch.object(settings, "sarvam_api_key", ""),
            patch.object(settings, "sarvam_fallback_to_whisper", True),
            patch.object(transcription, "transcribe_audio") as mock_whisper,
        ):
            with self.assertRaises(ValueError) as ctx:
                transcription.transcribe_audio_bytes(b"audio-bytes")

        self.assertIn("SARVAM_API_KEY", str(ctx.exception))
        mock_whisper.assert_not_called()

    def test_sarvam_failure_triggers_whisper_fallback_when_enabled(self):
        def failing_job(**kwargs):
            job = MagicMock()
            job.upload_files.return_value = True
            job.is_failed.return_value = True
            job.get_file_results.return_value = {"failed": ["chunk.webm"]}
            return job

        fake_sarvam = _make_fake_sarvam_module(failing_job)
        expected = [TranscriptLine(id=1, text="Fallback text", speaker="Unknown", timestamp="00:00")]

        with (
            patch.object(settings, "transcription_provider", "sarvam"),
            patch.object(settings, "sarvam_api_key", "secret-test-key"),
            patch.object(settings, "sarvam_fallback_to_whisper", True),
            patch.dict(sys.modules, {"sarvamai": fake_sarvam}),
            patch.object(transcription, "transcribe_audio", return_value=expected) as mock_whisper,
            self.assertLogs(transcription.logger, level="WARNING") as warn_ctx,
        ):
            lines = transcription.transcribe_audio_bytes(b"audio-bytes")

        warn_logs = "\n".join(warn_ctx.output)
        self.assertIn("Sarvam transcription failed:", warn_logs)
        self.assertIn("Attempting Whisper fallback (model=base)", warn_logs)
        self.assertNotIn("secret-test-key", warn_logs)

        mock_whisper.assert_called_once()
        self.assertEqual(lines, expected)

    def test_sarvam_failure_raises_when_fallback_disabled(self):
        def timeout_job(**kwargs):
            job = MagicMock()
            job.upload_files.return_value = True
            job.wait_until_complete.side_effect = TimeoutError("Timed out polling")
            return job

        fake_sarvam = _make_fake_sarvam_module(timeout_job)

        with (
            patch.object(settings, "transcription_provider", "sarvam"),
            patch.object(settings, "sarvam_api_key", "test-key"),
            patch.object(settings, "sarvam_fallback_to_whisper", False),
            patch.dict(sys.modules, {"sarvamai": fake_sarvam}),
            patch.object(transcription, "transcribe_audio") as mock_whisper,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                transcription.transcribe_audio_bytes(b"audio-bytes")

        self.assertIn("Timed out polling", str(ctx.exception))
        mock_whisper.assert_not_called()

    def test_both_providers_failing_raises_clear_error(self):
        def bad_json_job(**kwargs):
            job = MagicMock()
            job.upload_files.return_value = True
            job.is_failed.return_value = False

            def download_outputs(output_dir):
                (Path(output_dir) / "bad.json").write_text("{not-json", encoding="utf-8")
                return True

            job.download_outputs.side_effect = download_outputs
            return job

        fake_sarvam = _make_fake_sarvam_module(bad_json_job)

        with (
            patch.object(settings, "transcription_provider", "sarvam"),
            patch.object(settings, "sarvam_api_key", "test-key"),
            patch.object(settings, "sarvam_fallback_to_whisper", True),
            patch.dict(sys.modules, {"sarvamai": fake_sarvam}),
            patch.object(transcription, "transcribe_audio", side_effect=RuntimeError("Whisper crashed")),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                transcription.transcribe_audio_bytes(b"audio-bytes")

        self.assertIn("Whisper fallback failed", str(ctx.exception))


class TestRouterBehavior(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_sessions_upload_audio_preserves_unknown_and_uses_threadpool(self):
        session_id = "TEST-SESSION-UNKNOWN"
        fake_session = {
            "id": session_id,
            "context": "emergency",
            "mode": "passive-listening",
            "listening_status": "on",
            "transcript": [],
        }

        class FakeStore:
            def get(self, sid):
                return fake_session if sid == session_id else None

            def append_transcript_lines(self, sid, new_lines):
                base = len(fake_session["transcript"])
                persisted = [
                    {
                        "id": base + i + 1,
                        "text": item["text"],
                        "speaker": item["speaker"],
                        "timestamp": item["timestamp"],
                    }
                    for i, item in enumerate(new_lines)
                ]
                fake_session["transcript"].extend(persisted)
                return persisted

        mocked_lines = [
            TranscriptLine(id=1, text="Unclear utterance one.", speaker="Unknown", timestamp="00:01"),
            TranscriptLine(id=2, text="I have fever.", speaker="Patient", timestamp="00:04"),
        ]

        threadpool_calls = []

        async def spy_run_in_threadpool(func, *args, **kwargs):
            threadpool_calls.append(func.__name__)
            return mocked_lines

        with (
            patch("app.routers.sessions.store", FakeStore()),
            patch("app.routers.sessions.run_in_threadpool", side_effect=spy_run_in_threadpool),
        ):
            resp = self.client.post(
                f"/api/sessions/{session_id}/audio",
                files={"file": ("chunk.webm", b"x" * 1500, "audio/webm")},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(threadpool_calls, ["transcribe_audio_bytes"])
        data = resp.json()
        self.assertEqual(data["appended"], 2)
        self.assertEqual(data["transcript"][0]["speaker"], "Unknown")
        self.assertEqual(data["transcript"][1]["speaker"], "Patient")

    def test_pipeline_endpoint_uses_threadpool(self):
        threadpool_calls = []
        expected_result = {
            "raw_transcript": "Test",
            "transcript_lines": [{"id": 1, "text": "Test", "speaker": "Unknown", "timestamp": "00:00"}],
            "structured_medical_data": {},
            "confidence_per_field": {},
            "validation_notes": [],
        }

        async def spy_run_in_threadpool(func, *args, **kwargs):
            threadpool_calls.append(func.__name__)
            return expected_result

        with patch("app.routers.pipeline.run_in_threadpool", side_effect=spy_run_in_threadpool):
            resp = self.client.post(
                "/api/pipeline/run",
                files={"file": ("chunk.webm", b"x" * 1500, "audio/webm")},
                data={"qa_text": ""},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(threadpool_calls, ["run_pipeline"])
        self.assertEqual(resp.json(), expected_result)

    def test_app_logging_enables_info_without_duplicate_handlers(self):
        import importlib
        import logging
        import app.main as app_main

        app_logger = logging.getLogger("app")
        self.assertEqual(transcription.logger.getEffectiveLevel(), logging.INFO)
        meddoc_handlers = [h for h in app_logger.handlers if h.get_name() == "meddoc_app_stream"]
        self.assertEqual(len(meddoc_handlers), 1)

        importlib.reload(app_main)
        meddoc_handlers_after_reload = [h for h in app_logger.handlers if h.get_name() == "meddoc_app_stream"]
        self.assertEqual(len(meddoc_handlers_after_reload), 1)


if __name__ == "__main__":
    unittest.main()
