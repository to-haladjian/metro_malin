"""Storage of collected disruptions (Supabase PostgreSQL in production, SQLite in tests).

Three tables:
- `disruptions`: one row per PRIM disruption. An upsert on `id` makes collection
  idempotent: re-running the same collection duplicates nothing, it refreshes the content,
  `last_seen_at` and `times_seen`. `first_seen_at` is never overwritten.
- `collector_runs`: one row per run (success or failure), to monitor collector health.
- `message_extractions`: what the LLM extracted from a message text (`nlp.schema.Annotation`),
  keyed by a hash of the text. A text is extracted once, however many disruptions reuse it.
"""

import hashlib
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from urllib.parse import quote, unquote

from sqlalchemy import JSON, DateTime, Engine, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import NullPool

from metro_malin.collect.prim import DisruptionRecord

UPSERT_CHUNK = 500
UPDATABLE_COLUMNS = (
    "cause", "severity", "title", "short_message", "message", "tags", "last_update",
    "application_periods", "impacted_lines", "raw", "last_seen_at",
)


class Base(DeclarativeBase):
    pass


class Disruption(Base):
    __tablename__ = "disruptions"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    cause: Mapped[str | None] = mapped_column(String(64))
    severity: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(Text)
    short_message: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    last_update: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    application_periods: Mapped[list] = mapped_column(JSON, default=list)
    impacted_lines: Mapped[list] = mapped_column(JSON, default=list)
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    times_seen: Mapped[int] = mapped_column(Integer, default=1)


class CollectorRun(Base):
    __tablename__ = "collector_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))
    n_messages: Mapped[int] = mapped_column(Integer, default=0)
    n_new: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class MessageExtraction(Base):
    __tablename__ = "message_extractions"

    message_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    method: Mapped[str] = mapped_column(String(16))
    model: Mapped[str | None] = mapped_column(String(128))
    annotation: Mapped[dict] = mapped_column(JSON)
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def message_key(message: str | None) -> str:
    """Key of a message text: the same text published under several disruptions is extracted once."""
    return hashlib.sha256((message or "").strip().encode("utf-8")).hexdigest()


# scheme://user:password@host:port/db -- the password may itself contain '@', ':' or '#',
# so it is everything between the first ':' after the user and the LAST '@'.
_URL_WITH_PASSWORD = re.compile(r"^(?P<scheme>[\w+]+)://(?P<user>[^:/@]+):(?P<password>.*)@(?P<rest>[^@]+)$")


def normalize_url(url: str) -> str:
    """Make a Supabase connection string usable by SQLAlchemy + psycopg 3.

    - `postgresql://` (as copied from Supabase) becomes `postgresql+psycopg://`.
    - The password is percent-encoded, so characters such as `#`, `+` or `@` work as-is
      (an already-encoded password is left unchanged).
    - The `[YOUR-PASSWORD]` placeholder brackets, if left around the password, are rejected
      with an explicit message instead of an opaque authentication failure.
    """
    url = url.strip()
    match = _URL_WITH_PASSWORD.match(url)
    if match:
        password = match["password"]
        if password.startswith("[") and password.endswith("]"):
            raise ValueError(
                "DATABASE_URL: remove the [ ] around the password (Supabase shows them as a placeholder)."
            )
        url = f"{match['scheme']}://{match['user']}:{quote(unquote(password), safe='')}@{match['rest']}"
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str) -> Engine:
    """Engine for a short-lived run (cron): no connection pool.

    The Supabase transaction pooler (PgBouncer) does not support server-side prepared
    statements, so they are disabled for psycopg (`prepare_threshold=None`).
    """
    url = normalize_url(url)
    connect_args = {"prepare_threshold": None} if url.startswith("postgresql+psycopg") else {}
    return create_engine(url, poolclass=NullPool, connect_args=connect_args)


def init_db(engine: Engine) -> None:
    """Create missing tables (idempotent)."""
    Base.metadata.create_all(engine, checkfirst=True)


def _insert_for(dialect_name: str):
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:  # pragma: no cover - safeguard
        raise NotImplementedError(f"Unsupported database: {dialect_name}")
    return insert


def upsert_disruptions(session: Session, records: Iterable[DisruptionRecord], seen_at: datetime) -> int:
    """Insert or update disruptions; return how many were new."""
    rows = []
    for record in records:
        data = record.model_dump(mode="json", exclude={"last_update"})
        rows.append({
            **data,
            "last_update": record.last_update,
            "first_seen_at": seen_at,
            "last_seen_at": seen_at,
            "times_seen": 1,
        })
    if not rows:
        return 0

    ids = [row["id"] for row in rows]
    existing = set(session.scalars(select(Disruption.id).where(Disruption.id.in_(ids))))
    insert = _insert_for(session.get_bind().dialect.name)
    for start in range(0, len(rows), UPSERT_CHUNK):
        stmt = insert(Disruption).values(rows[start:start + UPSERT_CHUNK])
        updates = {col: stmt.excluded[col] for col in UPDATABLE_COLUMNS}
        updates["times_seen"] = Disruption.times_seen + 1
        session.execute(stmt.on_conflict_do_update(index_elements=[Disruption.id], set_=updates))
    return len(set(ids) - existing)


def record_run(session: Session, run: CollectorRun) -> None:
    session.add(run)


RECORD_COLUMNS = ("id", "cause", "severity", "title", "short_message", "message", "impacted_lines",
                  "application_periods", "first_seen_at", "last_seen_at")


def _aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; stored times are UTC."""
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def disruption_records(engine: Engine, *, seen_since: datetime | None = None, mode: str | None = None,
                       with_extractions: bool = False) -> list[dict]:
    """Collected disruptions as plain dicts, optionally only those seen since a time (still
    published) and those touching a mode ("Metro"). With `with_extractions`, a record whose text
    has been extracted carries it under "extraction" ({"annotation": ..., "method": ...})."""
    query = select(Disruption)
    if seen_since is not None:
        query = query.where(Disruption.last_seen_at >= seen_since)
    with Session(engine) as session:
        rows = session.scalars(query).all()
    records = []
    for row in rows:
        record = {column: getattr(row, column) for column in RECORD_COLUMNS}
        record["first_seen_at"], record["last_seen_at"] = _aware(row.first_seen_at), _aware(row.last_seen_at)
        if mode is None or any(line.get("mode") == mode for line in record["impacted_lines"] or []):
            records.append(record)
    if with_extractions and records:
        stored = extractions(engine, [message_key(record["message"]) for record in records])
        for record in records:
            found = stored.get(message_key(record["message"]))
            if found is not None:
                record["extraction"] = found
    return records


def extractions(engine: Engine, keys: Iterable[str]) -> dict[str, dict]:
    """Stored extractions of these message keys: key -> {"annotation", "method", "model"}."""
    keys = sorted(set(keys))
    found: dict[str, dict] = {}
    with Session(engine) as session:
        for start in range(0, len(keys), UPSERT_CHUNK):
            chunk = keys[start:start + UPSERT_CHUNK]
            for row in session.scalars(select(MessageExtraction).where(MessageExtraction.message_key.in_(chunk))):
                found[row.message_key] = {"annotation": row.annotation, "method": row.method, "model": row.model}
    return found


def save_extraction(session: Session, message: str, annotation: dict, *, method: str, model: str | None,
                    at: datetime) -> None:
    """Store (or replace) what was extracted from a message text."""
    session.merge(MessageExtraction(message_key=message_key(message), method=method, model=model,
                                    annotation=annotation, extracted_at=at))

