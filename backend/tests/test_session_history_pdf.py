import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import delete

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import database
from app.config import settings
from app.db_models import SessionRecord
from app.main import app
from app.models import (
    CaseContext,
    Confidence,
    FormFieldWithConfidence,
    LiveSummaryState,
    ReviewFormData,
    VitalSignsData,
)
from app.services.pdf_export import build_review_pdf
from app.store import _session_scope, store


def _make_summary(patient_name: str = "") -> LiveSummaryState:
    empty = FormFieldWithConfidence(value="", confidence=Confidence.low, filled=False)
    return LiveSummaryState(
        patientName=FormFieldWithConfidence(
            value=patient_name,
            confidence=Confidence.high if patient_name else Confidence.low,
            filled=bool(patient_name),
        ),
        patientAge=FormFieldWithConfidence(value="40", confidence=Confidence.high, filled=True),
        gender=FormFieldWithConfidence(value="Male", confidence=Confidence.high, filled=True),
        chiefComplaint=FormFieldWithConfidence(value="Chest pain", confidence=Confidence.high, filled=True),
        vitalSigns=VitalSignsData(
            bloodPressure=empty,
            heartRate=empty,
            temperature=empty,
            respiratoryRate=empty,
            oxygenSaturation=empty,
        ),
        medicalHistory=empty,
        riskFlags=empty,
    )


class TestSessionHistoryAndPdf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (settings.database_url or "").strip():
            raise unittest.SkipTest("DATABASE_URL is not configured")
        database.init_db()

    def setUp(self):
        self.client = TestClient(app)
        self.created_ids: list[str] = []

    def tearDown(self):
        if not self.created_ids:
            return
        with _session_scope() as db:
            db.execute(delete(SessionRecord).where(SessionRecord.id.in_(self.created_ids)))

    def _new_id(self, prefix: str = "TEST-P3") -> str:
        sid = f"{prefix}-{uuid.uuid4().hex[:8].upper()}"
        self.created_ids.append(sid)
        return sid

    def test_list_sessions_patient_name_and_status(self):
        sid_review = self._new_id("TEST-P3-REV")
        sid_summary = self._new_id("TEST-P3-SUM")
        sid_none = self._new_id("TEST-P3-NON")

        store.create(sid_review, CaseContext.emergency)
        store.set_review_form(sid_review, ReviewFormData(patientName="Review Name", chiefComplaint="Pain"))
        store.approve(sid_review)

        store.create(sid_summary, CaseContext.non_emergency)
        store.set_live_summary(sid_summary, _make_summary("Summary Name"))

        store.create(sid_none, CaseContext.emergency)

        resp = self.client.get("/api/sessions?limit=50")
        self.assertEqual(resp.status_code, 200)
        by_id = {row["id"]: row for row in resp.json()}

        self.assertEqual(by_id[sid_review]["patient_name"], "Review Name")
        self.assertTrue(by_id[sid_review]["approved"])

        self.assertEqual(by_id[sid_summary]["patient_name"], "Summary Name")
        self.assertFalse(by_id[sid_summary]["approved"])

        self.assertIsNone(by_id[sid_none]["patient_name"])
        self.assertFalse(by_id[sid_none]["approved"])

    def test_pdf_download_for_pending_session_does_not_approve_or_modify_form(self):
        sid = self._new_id("TEST-P3-PEND")
        store.create(sid, CaseContext.non_emergency)
        store.set_review_form(sid, ReviewFormData(patientName="Pending Patient", chiefComplaint="Fever"))

        with patch("app.routers.sessions.build_review_pdf", wraps=build_review_pdf) as spy_pdf:
            resp = self.client.get(f"/api/sessions/{sid}/pdf")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF-"))
        self.assertEqual(spy_pdf.call_args.kwargs["is_approved"], False)
        self.assertIsNone(spy_pdf.call_args.kwargs["approved_at"])

        after = store.get(sid)
        self.assertFalse(after["approved"])
        self.assertIsNone(after["approved_at"])
        self.assertEqual(after["review_form"]["patientName"], "Pending Patient")

    def test_pdf_download_for_approved_session_uses_approved_status(self):
        sid = self._new_id("TEST-P3-APPR")
        store.create(sid, CaseContext.emergency)
        store.set_live_summary(sid, _make_summary("Approved Patient"))
        store.approve(sid)

        with patch("app.routers.sessions.build_review_pdf", wraps=build_review_pdf) as spy_pdf:
            resp = self.client.get(f"/api/sessions/{sid}/pdf")

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content.startswith(b"%PDF-"))
        self.assertEqual(spy_pdf.call_args.kwargs["is_approved"], True)
        self.assertIsNotNone(spy_pdf.call_args.kwargs["approved_at"])

    def test_approve_endpoint_still_generates_approved_pdf(self):
        sid = self._new_id("TEST-P3-POSTAPPR")
        store.create(sid, CaseContext.emergency)
        store.set_live_summary(sid, _make_summary("Final Patient"))

        with patch("app.routers.sessions.build_review_pdf", wraps=build_review_pdf) as spy_pdf:
            resp = self.client.post(f"/api/sessions/{sid}/approve")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF-"))
        self.assertEqual(spy_pdf.call_args.kwargs["is_approved"], True)
        self.assertTrue(store.get(sid)["approved"])

    def test_pdf_missing_session_and_missing_form_summary_errors(self):
        missing = self.client.get("/api/sessions/NON-EXISTENT-999/pdf")
        self.assertEqual(missing.status_code, 404)

        sid_empty = self._new_id("TEST-P3-EMPTY")
        store.create(sid_empty, CaseContext.emergency)
        empty_resp = self.client.get(f"/api/sessions/{sid_empty}/pdf")
        self.assertEqual(empty_resp.status_code, 400)

    def test_put_review_rejects_approved_session(self):
        sid = self._new_id("TEST-P3-LOCKED")
        store.create(sid, CaseContext.emergency)
        store.set_review_form(sid, ReviewFormData(patientName="Locked Patient"))
        store.approve(sid)

        resp = self.client.put(
            f"/api/sessions/{sid}/review",
            json=ReviewFormData(patientName="Modified Name").model_dump(),
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(store.get(sid)["review_form"]["patientName"], "Locked Patient")

    def test_save_review_preserves_pending_review_without_approving(self):
        sid = self._new_id("TEST-P3-SAVEPEND")
        store.create(sid, CaseContext.emergency)

        resp = self.client.put(
            f"/api/sessions/{sid}/review",
            json=ReviewFormData(patientName="Saved Pending", chiefComplaint="Headache").model_dump(),
        )
        self.assertEqual(resp.status_code, 200)

        persisted = store.get(sid)
        self.assertFalse(persisted["approved"])
        self.assertIsNone(persisted["approved_at"])
        self.assertEqual(persisted["mode"], "review-pending")
        self.assertEqual(persisted["review_form"]["patientName"], "Saved Pending")

        # Dashboard list should show this session as unapproved & review-pending
        list_resp = self.client.get("/api/sessions?limit=50")
        row = next(r for r in list_resp.json() if r["id"] == sid)
        self.assertFalse(row["approved"])
        self.assertEqual(row["mode"], "review-pending")
        self.assertEqual(row["patient_name"], "Saved Pending")

        # Draft PDF should work and stay unapproved
        with patch("app.routers.sessions.build_review_pdf", wraps=build_review_pdf) as spy_pdf:
            pdf_resp = self.client.get(f"/api/sessions/{sid}/pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(spy_pdf.call_args.kwargs["is_approved"], False)


if __name__ == "__main__":
    unittest.main()
