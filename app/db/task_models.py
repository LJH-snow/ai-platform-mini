"""PostgreSQL job queue. Private input is removed when a worker wins a claim."""

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


class BackgroundTaskTable(Base):
    __tablename__ = "background_tasks"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "owner", "dedupe_key", name="uq_background_task_submission"
        ),
        CheckConstraint(
            "(status = 'queued') = (payload IS NOT NULL)",
            name="ck_background_task_payload",
        ),
        Index("ix_background_task_owner", "workspace_id", "owner", "created_at", "id"),
        Index("ix_background_task_queue", "status", "created_at", "id"),
        Index("ix_background_task_activity", "status", "updated_at"),
        Index("ix_background_task_capacity", "workspace_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64))
    owner: Mapped[str] = mapped_column(String(80))
    requester_id: Mapped[str] = mapped_column(String(64))
    key_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dedupe_key: Mapped[str | None] = mapped_column(String(64))
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True), deferred=True
    )
    progress: Mapped[dict[str, object]] = mapped_column(JSON)
    result: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(32))
