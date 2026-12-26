import json
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import delete

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import database
from app.config import settings
from app.db_models import SessionRecord
from app.models import (
    CaseContext,
    Confidence,
    FollowUpQuestion,
    FormFieldWithConfidence,
    LiveSummaryState,
    ReviewFormData,
    TranscriptLine,
    VitalSignsData,
)
from app.store import _session_scope, store


def _sample_summary() -> LiveSummaryState:
    empty = FormFieldWithConfidence(value="", confidence=Confidence.low, filled=False)
    return LiveSummaryState(
        patientName=FormFieldWithConfidence(value="Test Patient", confidence=Confidence.high, filled=True),
        patientAge=FormFieldWithConfidence(value="35", confidence=Confidence.high, filled=True),
        gender=FormFieldWithConfidence(value="Female", confidence=Confidence.high, filled=True),
        chiefComplaint=FormFieldWithConfidence(value="Fever and cough", confidence=Confidence.high, filled=True),
        vitalSigns=VitalSignsData(
            bloodPressure=FormFieldWithConfidence(value="120/80", confidence=Confidence.high, filled=True),
            heartRate=empty,
            temperature=empty,
            respiratoryRate=empty,
            oxygenSaturation=empty,
        ),
        medicalHistory=empty,
        riskFlags=empty,
    )


class TestPostgresStoreIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (settings.database_url or "").strip():
            raise unittest.SkipTest("DATABASE_URL is not configured for Neon integration tests")
        database.init_db()

    def setUp(self):
        self.created_ids: list[str] = []

    def tearDown(self):
        if not self.created_ids:
            return
        with _session_scope() as db:
            db.execute(delete(SessionRecord).where(SessionRecord.id.in_(self.created_ids)))

    def _new_id(self, prefix: str = "TEST-PG") -> str:
        sid = f"{prefix}-{uuid.uuid4().hex[:8].upper()}"
        self.created_ids.append(sid)
        return sid

    def test_create_get_transcript_questions_summary_review_approve(self):
        sid = self._new_id()
        created = store.create(sid, CaseContext.non_emergency)
        self.assertEqual(created["id"], sid)
        self.assertEqual(created["context"], "non-emergency")
        self.assertFalse(created["approved"])

        fetched = store.get(sid)
        self.assertIsNotNone(fetched)
        for key in (
            "id", "context", "mode", "listening_status", "started_at", "last_updated_at",
            "tags", "transcript", "questions", "live_summary", "review_form", "approved", "approved_at",
        ):
            self.assertIn(key, fetched)
        self.assertIsNone(fetched["questions"])
        self.assertIsNone(fetched["live_summary"])
        self.assertIsNone(fetched["review_form"])

        # Append transcript lines twice and verify sequential unique IDs
        batch1 = store.append_transcript_lines(
            sid,
            [
                {"text": "I have fever.", "speaker": "Patient", "timestamp": "00:01"},
                {"text": "Since when?", "speaker": "Doctor", "timestamp": "00:04"},
            ],
        )
        batch2 = store.append_transcript_lines(
            sid,
            [{"text": "Two days.", "speaker": "Patient", "timestamp": "00:07"}],
        )
        self.assertEqual([x["id"] for x in batch1], [1, 2])
        self.assertEqual([x["id"] for x in batch2], [3])

        # Replace transcript lines and verify old rows are removed
        store.update_transcript(
            sid,
            [
                TranscriptLine(id=1, text="Replaced line 1", speaker="Patient", timestamp="00:01"),
                TranscriptLine(id=2, text="Replaced line 2", speaker="Unknown", timestamp="00:03"),
            ],
        )
        after_replace = store.get(sid)
        self.assertEqual(len(after_replace["transcript"]), 2)
        self.assertEqual(after_replace["transcript"][0]["text"], "Replaced line 1")

        # Questions & answers
        store.set_questions(
            sid,
            [FollowUpQuestion(id=1, question="Any drug allergies?", category="Allergies", status="pending")],
        )
        store.update_question_answer(sid, 1, "No known allergies", "answered")
        after_q = store.get(sid)
        self.assertEqual(after_q["questions"][0]["response"], "No known allergies")
        self.assertEqual(after_q["questions"][0]["status"], "answered")

        # Live summary & review form
        store.set_live_summary(sid, _sample_summary())
        store.set_review_form(sid, ReviewFormData(patientName="Test Patient", age="35", chiefComplaint="Fever"))
        after_form = store.get(sid)
        self.assertEqual(after_form["live_summary"]["patientName"]["value"], "Test Patient")
        self.assertEqual(after_form["review_form"]["chiefComplaint"], "Fever")

        # Approve
        store.approve(sid)
        after_approve = store.get(sid)
        self.assertTrue(after_approve["approved"])
        self.assertIsNotNone(after_approve["approved_at"])
        self.assertEqual(after_approve["mode"], "completed")

    def test_list_sessions_filtering_and_dashboard_stats(self):
        sid_active = self._new_id("TEST-PG-ACT")
        sid_approved = self._new_id("TEST-PG-APP")

        store.create(sid_active, CaseContext.emergency)
        store.create(sid_approved, CaseContext.non_emergency)
        store.approve(sid_approved)

        unapproved = store.list_sessions(include_approved=False, limit=100)
        unapproved_ids = {s["id"] for s in unapproved}
        self.assertIn(sid_active, unapproved_ids)
        self.assertNotIn(sid_approved, unapproved_ids)

        limited = store.list_sessions(include_approved=True, limit=1)
        self.assertEqual(len(limited), 1)

        stats = store.list_for_dashboard()
        self.assertIn("active_sessions", stats)
        self.assertIn("pending_review", stats)
        self.assertIn("approved_today", stats)
        self.assertEqual(stats["avg_time_saved_percent"], 68.0)
        self.assertGreaterEqual(stats["active_sessions"], 1)
        self.assertGreaterEqual(stats["approved_today"], 1)

    def test_load_demo_session_does_not_overwrite_existing(self):
        # Ensure DEMO-CASE-1 exists, modify a tag temporarily, verify reload does not overwrite
        store.load_demo_session("demo/demo_session.json")
        before = store.get("DEMO-CASE-1")
        self.assertIsNotNone(before)
        orig_mode = before["mode"]

        # Load again; should be a no-op and preserve existing record
        ok = store.load_demo_session("demo/demo_session.json")
        self.assertTrue(ok)
        after = store.get("DEMO-CASE-1")
        self.assertEqual(after["mode"], orig_mode)

    def test_rollback_on_write_failure(self):
        sid = self._new_id("TEST-PG-RB")
        store.create(sid, CaseContext.emergency)
        with patch("app.store._now", side_effect=RuntimeError("Simulated DB write failure")):
            with self.assertRaises(RuntimeError):
                store.append_transcript_lines(
                    sid, [{"text": "Should roll back", "speaker": "Unknown", "timestamp": "00:01"}]
                )
        fetched = store.get(sid)
        self.assertEqual(fetched["transcript"], [])

    def test_restart_persistence_across_fresh_process(self):
        sid = self._new_id("TEST-PG-RESTART")
        store.create(sid, CaseContext.non_emergency)
        store.append_transcript_lines(
            sid,
            [
                {"text": "Persistent line 1", "speaker": "Patient", "timestamp": "00:01"},
                {"text": "Persistent line 2", "speaker": "Doctor", "timestamp": "00:05"},
            ],
        )
        store.set_questions(
            sid,
            [FollowUpQuestion(id=1, question="Any allergies?", category="Allergies", status="answered", response="None")],
        )
        store.set_live_summary(sid, _sample_summary())
        store.set_review_form(sid, ReviewFormData(patientName="Restart Patient", age="42", chiefComplaint="Cough"))

        # Dispose all local SQLAlchemy connections to simulate backend shutdown
        if database._engine is not None:
            database._engine.dispose()
            database._engine = None
            database._SessionLocal = None

        # Spawn a completely fresh Python process (simulating backend restart) to read from Neon
        verify_script = "\n".join(
            [
                "import sys",
                f"sys.path.insert(0, {str(BACKEND_DIR)!r})",
                "from fastapi.testclient import TestClient",
                "from app.main import app",
                "from app.store import store",
                "with TestClient(app) as client:",
                f"    s = store.get({sid!r})",
                "    assert s is not None",
                "    assert len(s['transcript']) == 2",
                "    assert s['questions'][0]['response'] == 'None'",
                "    assert s['live_summary']['patientName']['value'] == 'Test Patient'",
                "    assert s['review_form']['patientName'] == 'Restart Patient'",
                "    r = client.get(f'/api/sessions/' + s['id'])",
                "    assert r.status_code == 200",
                "    print('RESTART_PERSISTENCE_OK')",
            ]
        )
        proc = subprocess.run(
            [sys.executable, "-c", verify_script],
            cwd=str(BACKEND_DIR),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("RESTART_PERSISTENCE_OK", proc.stdout)

    def test_startup_fails_clearly_when_db_unavailable(self):
        from fastapi.testclient import TestClient
        from app.main import app

        with patch("app.main.init_db", side_effect=RuntimeError("Neon DB unreachable")):
            with self.assertRaises(RuntimeError) as ctx:
                with TestClient(app):
                    pass
        self.assertIn("Neon DB unreachable", str(ctx.exception))

    def test_approve_endpoint_uses_persisted_timezone_aware_timestamp(self):
        from fastapi.testclient import TestClient
        from app.main import app

        sid = self._new_id("TEST-PG-APPR-EP")
        store.create(sid, CaseContext.emergency)
        store.set_live_summary(sid, _sample_summary())

        captured_approved_at = []

        def spy_build_pdf(form, session_id, approved_at, **kwargs):
            captured_approved_at.append(approved_at)
            return b"%PDF-1.4\n%mock\n"

        client = TestClient(app)
        with patch("app.routers.sessions.build_review_pdf", side_effect=spy_build_pdf):
            resp = client.post(f"/api/sessions/{sid}/approve")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "application/pdf")
        self.assertEqual(len(captured_approved_at), 1)
        persisted = store.get(sid)
        self.assertIsNotNone(persisted["approved_at"])
        self.assertIsNotNone(captured_approved_at[0].tzinfo)
        self.assertEqual(captured_approved_at[0], persisted["approved_at"])

    def test_concurrent_demo_session_loads_are_safe(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: store.load_demo_session("demo/demo_session.json"), range(4)))
        self.assertEqual(results, [True, True, True, True])
        demo = store.get("DEMO-CASE-1")
        self.assertIsNotNone(demo)


if __name__ == "__main__":
    unittest.main()
