"""数据模型：活动（名额计数）与报名记录（含候补序号）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


def uuid_column_type():
    """主键列类型：SQLite 存 36 位字符串，PostgreSQL 用原生 UUID 类型。"""

    from sqlalchemy import String
    from sqlalchemy.dialects.postgresql import UUID as PgUUID
    return String(36).with_variant(PgUUID(as_uuid=False), "postgresql")


class Activity(Base):
    """活动：capacity 为名额上限，enrolled_count 为已占名额，waitlist_seq 为已发放的最大候补序号。"""

    __tablename__ = "activities"
    __table_args__ = (
        CheckConstraint("capacity >= 0", name="ck_activities_capacity_non_negative"),
        CheckConstraint(
            "enrolled_count >= 0 AND enrolled_count <= capacity",
            name="ck_activities_no_oversell",
        ),
        CheckConstraint("waitlist_seq >= 0", name="ck_activities_waitlist_seq"),
    )

    id: Mapped[str] = mapped_column(uuid_column_type(), primary_key=True, default=new_uuid)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    enrolled_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    waitlist_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Enrollment(Base):
    """报名记录：同一活动同一会员只能有一条记录（唯一约束兜底防重复报名）。"""

    __tablename__ = "enrollments"
    __table_args__ = (
        UniqueConstraint("activity_id", "member_id", name="uq_enrollments_activity_member"),
        UniqueConstraint("activity_id", "waitlist_no", name="uq_enrollments_waitlist_no"),
        CheckConstraint("status IN ('enrolled', 'waitlisted')", name="ck_enrollments_status"),
        CheckConstraint(
            "(status = \u0027enrolled\u0027 AND waitlist_no IS NULL) OR "
            "(status = \u0027waitlisted\u0027 AND waitlist_no IS NOT NULL AND waitlist_no >= 1)",
            name="ck_enrollments_waitlist_no",
        ),
        Index("ix_enrollments_activity_status", "activity_id", "status"),
    )

    id: Mapped[str] = mapped_column(uuid_column_type(), primary_key=True, default=new_uuid)
    activity_id: Mapped[str] = mapped_column(
        uuid_column_type(), ForeignKey("activities.id", ondelete="CASCADE"), nullable=False
    )
    member_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    waitlist_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    arrival_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
