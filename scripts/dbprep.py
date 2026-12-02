"""压测前的库准备：建表、清掉上一次压测的同名活动与流水、按给定容量新建活动。

服务端与压测端共用这一个模块，保证“重置”这件事只有一处实现。
活动编号用固定的 UUID：PostgreSQL 16 的主键是原生 UUID 类型，脚本与检查脚本共用这一常量。
"""

from __future__ import annotations

from sqlalchemy import text

from app.config import Settings
from app.db import Base, build_engine, build_session_factory, server_version
from app.enrollment import EnrollmentService


ACTIVITY_ID = "3f1c2a54-0b7e-4f6a-9d21-8c5e7a0b2973"


def purge_activity(engine, activity_id: str) -> None:
    """删掉活动与其报名流水，保证下次压测从 0 个名额起步（外键级联删除流水）。"""

    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM enrollments WHERE activity_id = :aid"), {"aid": activity_id}
        )
        conn.execute(text("DELETE FROM activities WHERE id = :aid"), {"aid": activity_id})


def seed_activity(
    activity_id: str, title: str, capacity: int, settings: Settings | None = None
) -> str:
    """建表 + 重置 + 新建活动，返回数据库版本串（写进报告的“数据库”一行）。"""

    engine = build_engine(settings or Settings.from_env())
    try:
        Base.metadata.create_all(engine)
        purge_activity(engine, activity_id)
        service = EnrollmentService(engine, build_session_factory(engine))
        service.create_activity(title, capacity, activity_id)
        return server_version(engine)
    finally:
        engine.dispose()


def describe_database(settings: Settings | None = None) -> str:
    """读当前配置所指数据库的版本串（不含地址与口令）。"""

    engine = build_engine(settings or Settings.from_env())
    try:
        return server_version(engine)
    finally:
        engine.dispose()