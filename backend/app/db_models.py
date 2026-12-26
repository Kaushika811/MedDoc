"""
SQLAlchemy ORM models for MedDoc PostgreSQL persistence.
"""
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class SessionRecord(Base):
    """Core consultation session metadata."""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    context: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    listening_status: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    tags: Mapped[Optional[list[str]]] = mapped_column(JSON, nullable=True)
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    transcript_lines: Mapped[list["TranscriptLineRecord"]] = relationship(
        "TranscriptLineRecord",
        back_populates="session",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="TranscriptLineRecord.line_id",
    )
    session_data: Mapped[Optional["SessionDataRecord"]] = relationship(
        "SessionDataRecord",
        back_populates="session",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class TranscriptLineRecord(Base):
    """Individual transcript line belonging to a consultation session."""

    __tablename__ = "transcript_lines"
    __table_args__ = (
        UniqueConstraint("session_id", "line_id", name="uq_transcript_lines_session_line_id"),
        Index("ix_transcript_lines_session_line_id", "session_id", "line_id"),
    )

    pk: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    line_id: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    speaker: Mapped[str] = mapped_column(String(32), nullable=False, default="Unknown")
    timestamp: Mapped[str] = mapped_column(String(32), nullable=False)

    session: Mapped[SessionRecord] = relationship(
        "SessionRecord", back_populates="transcript_lines"
    )


class SessionDataRecord(Base):
    """Nested clinical JSONB payloads associated with a consultation session."""

    __tablename__ = "session_data"

    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    questions: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(JSONB, nullable=True)
    live_summary: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    review_form: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB, nullable=True)

    session: Mapped[SessionRecord] = relationship(
        "SessionRecord", back_populates="session_data"
    )
