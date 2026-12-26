"""
PostgreSQL database foundation using SQLAlchemy 2.x and psycopg 3.
Engine creation and connectivity are lazy so app import and /health work without DATABASE_URL.
"""
from collections.abc import Generator
from typing import Optional

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    """Declarative base for all SQLAlchemy ORM models."""


_engine: Optional[Engine] = None
_SessionLocal: Optional[sessionmaker[Session]] = None


def normalize_database_url(url: str) -> str:
    """
    Normalize a PostgreSQL URL to use the psycopg 3 SQLAlchemy dialect.
    Raises ValueError if DATABASE_URL is empty.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError(
            "DATABASE_URL is not configured. Set DATABASE_URL in backend/.env or environment variables."
        )
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://"):]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://"):]
    return cleaned


def get_engine() -> Engine:
    """Lazily create and return the SQLAlchemy Engine configured for Neon PostgreSQL."""
    global _engine
    if _engine is None:
        db_url = normalize_database_url(settings.database_url)
        _engine = create_engine(
            db_url,
            pool_size=5,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=300,
            pool_timeout=10,
            future=True,
        )
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Lazily create and return the SQLAlchemy session factory."""
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
    return _SessionLocal


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session and ensure it is closed after use."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create all database tables idempotently using SQLAlchemy metadata."""
    import app.db_models  # noqa: F401

    try:
        Base.metadata.create_all(bind=get_engine())
    except ValueError:
        raise
    except SQLAlchemyError as exc:
        raise RuntimeError(f"Failed to initialize database schema: {exc}") from exc


def check_db_connection() -> bool:
    """Perform a lightweight SELECT 1 check against PostgreSQL."""
    try:
        engine = get_engine()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except ValueError:
        raise
    except SQLAlchemyError as exc:
        raise RuntimeError(f"Database connectivity check failed: {exc}") from exc
