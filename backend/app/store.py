"""
PostgreSQL-backed session store using SQLAlchemy 2.x and Neon PostgreSQL.
"""
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_session_factory
from app.db_models import SessionDataRecord, SessionRecord, TranscriptLineRecord
from app.models import (
    CaseContext,
    FollowUpQuestion,
    LiveSummaryState,
    ListeningStatus,
    ReviewFormData,
    SessionMode,
    TranscriptLine,
)

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc_datetime(val: Any) -> Optional[datetime]:
    """Parse an ISO datetime string or datetime into a timezone-aware UTC datetime."""
    if val is None:
        return None
    if isinstance(val, str):
        dt_str = val.strip()
        if dt_str.endswith("Z"):
            dt_str = dt_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(dt_str)
    elif isinstance(val, datetime):
        dt = val
    else:
        raise ValueError(f"Unsupported datetime value: {val!r}")
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _session_to_dict(record: SessionRecord) -> dict[str, Any]:
    """Convert an ORM SessionRecord into the plain dictionary contract expected by routers."""
    transcript = [
        {
            "id": line.line_id,
            "text": line.text,
            "speaker": line.speaker,
            "timestamp": line.timestamp,
        }
        for line in sorted(record.transcript_lines, key=lambda item: item.line_id)
    ]
    data_rec = record.session_data
    return {
        "id": record.id,
        "context": record.context,
        "mode": record.mode,
        "listening_status": record.listening_status,
        "started_at": record.started_at,
        "last_updated_at": record.last_updated_at,
        "tags": record.tags,
        "transcript": transcript,
        "questions": data_rec.questions if data_rec else None,
        "live_summary": data_rec.live_summary if data_rec else None,
        "review_form": data_rec.review_form if data_rec else None,
        "approved": record.approved,
        "approved_at": record.approved_at,
    }


@contextmanager
def _session_scope() -> Iterator[Session]:
    """Provide a transactional SQLAlchemy Session scope with automatic rollback and close."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


class SessionStore:
    def create(self, session_id: str, context: CaseContext) -> dict[str, Any]:
        now = _now()
        ctx_val = context.value if isinstance(context, CaseContext) else str(context)
        with _session_scope() as db:
            record = SessionRecord(
                id=session_id,
                context=ctx_val,
                mode=SessionMode.passive_listening.value,
                listening_status=ListeningStatus.on.value,
                started_at=now,
                last_updated_at=now,
                tags=["Listening"],
                approved=False,
                approved_at=None,
            )
            data_rec = SessionDataRecord(
                session_id=session_id,
                questions=None,
                live_summary=None,
                review_form=None,
            )
            db.add(record)
            db.add(data_rec)
            db.flush()
            return {
                "id": record.id,
                "context": record.context,
                "mode": record.mode,
                "listening_status": record.listening_status,
                "started_at": record.started_at,
                "last_updated_at": record.last_updated_at,
                "tags": record.tags,
                "transcript": [],
                "questions": None,
                "live_summary": None,
                "review_form": None,
                "approved": False,
                "approved_at": None,
            }

    def get(self, session_id: str) -> Optional[dict[str, Any]]:
        with _session_scope() as db:
            stmt = (
                select(SessionRecord)
                .options(
                    selectinload(SessionRecord.transcript_lines),
                    selectinload(SessionRecord.session_data),
                )
                .where(SessionRecord.id == session_id)
            )
            record = db.scalar(stmt)
            if not record:
                return None
            return _session_to_dict(record)

    def _get_locked_session(self, db: Session, session_id: str) -> Optional[SessionRecord]:
        stmt = select(SessionRecord).where(SessionRecord.id == session_id).with_for_update()
        return db.scalar(stmt)

    def _ensure_session_data(self, db: Session, session_id: str) -> SessionDataRecord:
        data_rec = db.get(SessionDataRecord, session_id)
        if data_rec is None:
            data_rec = SessionDataRecord(session_id=session_id)
            db.add(data_rec)
            db.flush()
        return data_rec

    def update_transcript(self, session_id: str, lines: list[TranscriptLine]) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            db.execute(
                delete(TranscriptLineRecord).where(TranscriptLineRecord.session_id == session_id)
            )
            db.flush()
            seen_ids: set[int] = set()
            next_fallback_id = 1
            for line in lines:
                line_id = line.id if isinstance(line.id, int) and line.id > 0 and line.id not in seen_ids else None
                if line_id is None:
                    while next_fallback_id in seen_ids:
                        next_fallback_id += 1
                    line_id = next_fallback_id
                seen_ids.add(line_id)
                db.add(
                    TranscriptLineRecord(
                        session_id=session_id,
                        line_id=line_id,
                        text=line.text,
                        speaker=line.speaker,
                        timestamp=line.timestamp,
                    )
                )
            record.last_updated_at = _now()

    def append_transcript_lines(self, session_id: str, new_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not new_lines:
            return []
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return []
            max_id = db.scalar(
                select(func.coalesce(func.max(TranscriptLineRecord.line_id), 0)).where(
                    TranscriptLineRecord.session_id == session_id
                )
            ) or 0

            persisted: list[dict[str, Any]] = []
            for idx, item in enumerate(new_lines):
                assigned_id = max_id + idx + 1
                speaker = item.get("speaker") or "Unknown"
                text = item.get("text") or ""
                timestamp = item.get("timestamp") or "00:00"
                db.add(
                    TranscriptLineRecord(
                        session_id=session_id,
                        line_id=assigned_id,
                        text=text,
                        speaker=speaker,
                        timestamp=timestamp,
                    )
                )
                persisted.append(
                    {
                        "id": assigned_id,
                        "text": text,
                        "speaker": speaker,
                        "timestamp": timestamp,
                    }
                )
            record.last_updated_at = _now()
            return persisted

    def set_questions(self, session_id: str, questions: list[FollowUpQuestion]) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            data_rec = self._ensure_session_data(db, session_id)
            data_rec.questions = [q.model_dump(mode="json") for q in questions]
            flag_modified(data_rec, "questions")
            record.mode = SessionMode.assisted_questioning.value
            record.last_updated_at = _now()

    def update_question_answer(
        self,
        session_id: str,
        question_id: int,
        response: Optional[str],
        status: str,
    ) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            data_rec = db.get(SessionDataRecord, session_id)
            if not data_rec or not data_rec.questions:
                return
            updated_questions = []
            for q in data_rec.questions:
                q_copy = dict(q)
                if q_copy.get("id") == question_id:
                    q_copy["response"] = response
                    q_copy["status"] = status
                updated_questions.append(q_copy)
            data_rec.questions = updated_questions
            flag_modified(data_rec, "questions")
            record.last_updated_at = _now()

    def set_live_summary(self, session_id: str, summary: LiveSummaryState) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            data_rec = self._ensure_session_data(db, session_id)
            data_rec.live_summary = summary.model_dump(mode="json")
            flag_modified(data_rec, "live_summary")
            record.mode = SessionMode.review_pending.value
            record.tags = ["Awaiting Review"]
            record.listening_status = ListeningStatus.reviewing.value
            record.last_updated_at = _now()

    def set_review_form(self, session_id: str, form: ReviewFormData) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            data_rec = self._ensure_session_data(db, session_id)
            data_rec.review_form = form.model_dump(mode="json")
            flag_modified(data_rec, "review_form")
            if not record.approved:
                record.mode = SessionMode.review_pending.value
                record.tags = ["Awaiting Review"]
                record.listening_status = ListeningStatus.reviewing.value
            record.last_updated_at = _now()

    def approve(self, session_id: str) -> None:
        now = _now()
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            record.approved = True
            record.approved_at = now
            record.mode = SessionMode.completed.value
            record.listening_status = ListeningStatus.locked.value
            record.tags = []
            record.last_updated_at = now

    def set_listening_status(self, session_id: str, status: ListeningStatus) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            record.listening_status = status.value if isinstance(status, ListeningStatus) else str(status)
            record.last_updated_at = _now()

    def set_mode(self, session_id: str, mode: SessionMode) -> None:
        with _session_scope() as db:
            record = self._get_locked_session(db, session_id)
            if not record:
                return
            record.mode = mode.value if isinstance(mode, SessionMode) else str(mode)
            record.last_updated_at = _now()

    def list_sessions(
        self,
        *,
        include_approved: bool = True,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with _session_scope() as db:
            stmt = select(SessionRecord).options(
                selectinload(SessionRecord.transcript_lines),
                selectinload(SessionRecord.session_data),
            )
            if not include_approved:
                stmt = stmt.where(SessionRecord.approved.is_(False))
            stmt = stmt.order_by(SessionRecord.last_updated_at.desc()).limit(limit)
            records = db.scalars(stmt).all()
            return [_session_to_dict(r) for r in records]

    def list_for_dashboard(self) -> dict[str, Any]:
        today_start = _now().replace(hour=0, minute=0, second=0, microsecond=0)
        with _session_scope() as db:
            active = db.scalar(
                select(func.count(SessionRecord.id)).where(
                    SessionRecord.mode.in_(["passive-listening", "assisted-questioning"]),
                    SessionRecord.approved.is_(False),
                )
            ) or 0
            pending_review = db.scalar(
                select(func.count(SessionRecord.id)).where(
                    SessionRecord.mode == "review-pending",
                    SessionRecord.approved.is_(False),
                )
            ) or 0
            approved_today = db.scalar(
                select(func.count(SessionRecord.id)).where(
                    SessionRecord.approved.is_(True),
                    SessionRecord.approved_at.is_not(None),
                    SessionRecord.approved_at >= today_start,
                )
            ) or 0
        return {
            "active_sessions": int(active),
            "pending_review": int(pending_review),
            "approved_today": int(approved_today),
            "avg_time_saved_percent": 68.0,
        }

    def load_demo_session(self, demo_file_path: str) -> bool:
        """
        Load a demo session from JSON file if its ID does not already exist in PostgreSQL.
        Never overwrites an existing demo session.
        """
        try:
            demo_path = Path(__file__).parent / demo_file_path
            if not demo_path.exists():
                return False
            with open(demo_path, "r", encoding="utf-8") as f:
                demo_data = json.load(f)

            session_id = demo_data["id"]
            started_at = _parse_utc_datetime(demo_data.get("started_at")) or _now()
            last_updated_at = _parse_utc_datetime(demo_data.get("last_updated_at")) or started_at
            approved_at = _parse_utc_datetime(demo_data.get("approved_at"))

            with _session_scope() as db:
                insert_stmt = (
                    pg_insert(SessionRecord)
                    .values(
                        id=session_id,
                        context=demo_data["context"],
                        mode=demo_data["mode"],
                        listening_status=demo_data["listening_status"],
                        started_at=started_at,
                        last_updated_at=last_updated_at,
                        tags=demo_data.get("tags"),
                        approved=bool(demo_data.get("approved", False)),
                        approved_at=approved_at,
                    )
                    .on_conflict_do_nothing(index_elements=["id"])
                    .returning(SessionRecord.id)
                )
                inserted_id = db.scalar(insert_stmt)
                if inserted_id is None:
                    return True

                for idx, line in enumerate(demo_data.get("transcript") or []):
                    line_id = line.get("id") if isinstance(line.get("id"), int) else idx + 1
                    db.add(
                        TranscriptLineRecord(
                            session_id=session_id,
                            line_id=line_id,
                            text=line.get("text") or "",
                            speaker=line.get("speaker") or "Unknown",
                            timestamp=line.get("timestamp") or "00:00",
                        )
                    )

                db.add(
                    SessionDataRecord(
                        session_id=session_id,
                        questions=demo_data.get("questions"),
                        live_summary=demo_data.get("live_summary"),
                        review_form=demo_data.get("review_form"),
                    )
                )
            return True
        except Exception as exc:
            logger.warning("Failed to load demo session %s: %s", demo_file_path, exc)
            return False


store = SessionStore()
