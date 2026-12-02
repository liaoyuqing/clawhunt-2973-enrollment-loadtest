"""报名写入器：查重、抢名额、排候补各是一条语句，行锁只在语句内持有。

为什么不会超卖：抢名额用的是
``UPDATE activities SET enrolled_count = enrolled_count + 1 WHERE id = :id AND enrolled_count < capacity``，
“判断还有没有名额”和“把名额减一”在同一条语句里完成；PostgreSQL 执行时对该活动行加行锁，
同一时刻只有一个事务能改动这一行，等锁的请求拿到锁后按 READ COMMITTED 重读最新已提交的行，
``enrolled_count < capacity`` 不成立时语句影响 0 行，抢不到就进候补。表上另有
``CHECK (enrolled_count <= capacity)`` 兜底，即使语句写错也插不进超卖的数据。

为什么候补序号不会重号：序号由
``UPDATE activities SET waitlist_seq = waitlist_seq + 1 ... RETURNING waitlist_seq``
在同一条语句里“读旧值 + 写新值 + 返回”，同样由活动行锁串行化；``enrollments`` 上
``UNIQUE (activity_id, waitlist_no)`` 与 ``UNIQUE (activity_id, member_id)`` 两道唯一约束兜底，
重复序号与重复报名都会在数据库层被拒绝。

为什么事务要短：验收库是跨公网访问的 PostgreSQL 16，一次往返约 40 毫秒，事务持锁时间直接等于
排队时间。所以这里不做“先锁行再在应用里算”的长事务，判定与写入都交给数据库自己完成，
应用层不持有活动行锁。

``EnrollmentService``（app/enrollment.py）是同一套语义的 ORM 版本，保留给单测与库内直连场景；
路由层使用本写入器。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from sqlalchemy import Engine, text

from app.config import Settings
from app.db import build_engine, dispose_engine
from app.models import new_uuid, utcnow

# updated_at 与 created_at 用 Python 侧取的时间戳：SQLite 没有 now() 函数，
# 同一段 SQL 要能在 SQLite 与 PostgreSQL 16 两条路径上都跑通。
NOWS = "(:now)"


@dataclass(frozen=True)
class Result:
    status: str
    member_id: str
    waitlist_no: int | None
    enrolled_count: int
    capacity: int
    duplicate: bool
    latency_ms: float


class ActivityMissing(Exception):
    """活动不存在。"""


CLAIM_SQL = text(
    f"UPDATE activities SET enrolled_count = enrolled_count + 1, updated_at = {NOWS} "
    "WHERE id = :aid AND enrolled_count < capacity "
    "RETURNING enrolled_count, capacity"
)

WAITLIST_SQL = text(
    f"UPDATE activities SET waitlist_seq = waitlist_seq + 1, updated_at = {NOWS} "
    "WHERE id = :aid RETURNING waitlist_seq, enrolled_count, capacity"
)

SEEN_SQL = text(
    "SELECT status, waitlist_no, (SELECT capacity FROM activities WHERE id = :aid) "
    "FROM enrollments WHERE activity_id = :aid AND member_id = :mid"
)

SEEN_ACTIVITY_SQL = text(
    "SELECT id, capacity, enrolled_count FROM activities WHERE id = :aid"
)

INSERT_ENROLLED = text(
    "INSERT INTO enrollments "
    "(id, activity_id, member_id, status, waitlist_no, arrival_ms, created_at) "
    f"VALUES (:id, :aid, :mid, 'enrolled', NULL, :arrival, {NOWS})"
)

INSERT_WAITLISTED = text(
    "INSERT INTO enrollments "
    "(id, activity_id, member_id, status, waitlist_no, arrival_ms, created_at) "
    f"VALUES (:id, :aid, :mid, 'waitlisted', :no, :arrival, {NOWS})"
)


class EnrollmentWriter:
    """按“短事务 + 行锁交给数据库”的方式写报名结果。"""

    def __init__(self, settings: Settings, engine: Engine | None = None) -> None:
        self.settings = settings
        self._owns_engine = engine is None
        self.engine = engine if engine is not None else build_engine(settings)

    def close(self) -> None:
        if self._owns_engine:
            dispose_engine(self.engine)

    def _activity_or_raise(self, session, activity_id: str) -> tuple[int, int]:
        row = session.execute(SEEN_ACTIVITY_SQL, {"aid": activity_id}).first()
        if row is None:
            raise ActivityMissing(activity_id)
        return int(row.capacity), int(row.enrolled_count)

    def ping(self, activity_id: str) -> int:
        """一条轻量查询，用于在真正压测前给连接池预热。"""
        with self.engine.connect() as conn:
            row = conn.execute(
                text("SELECT enrolled_count FROM activities WHERE id = :aid"),
                {"aid": activity_id},
            ).first()
        return int(row[0]) if row is not None else 0

    def enroll(self, activity_id: str, member_id: str, arrival_ms: int | None) -> Result:
        started = time.perf_counter()
        params = {
            "aid": activity_id,
            "mid": member_id,
            "arrival": arrival_ms,
            "now": utcnow(),
        }

        # 查重与活动存在性、容量核对放进同一个只读会话：同一个连接，两次往返
        duplicate = None
        with self.engine.connect() as conn:
            seen = conn.execute(SEEN_SQL, params).first()
            if seen is not None:
                duplicate = (str(seen[0]), seen[1], int(seen[2] or 0))
            else:
                activity = conn.execute(SEEN_ACTIVITY_SQL, {"aid": activity_id}).first()
                if activity is None:
                    raise ActivityMissing(activity_id)
        if duplicate is not None:
            return Result(
                status=duplicate[0],
                member_id=member_id,
                waitlist_no=duplicate[1],
                enrolled_count=0,
                capacity=duplicate[2],
                duplicate=True,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        claimed = None
        no = new_uuid()
        with self.engine.begin() as conn:
            row = conn.execute(CLAIM_SQL, params).first()
            if row is not None:
                claimed = (int(row.enrolled_count), int(row.capacity))
                conn.execute(INSERT_ENROLLED, {**params, "id": no})

        if claimed is not None:
            return Result(
                status="enrolled",
                member_id=member_id,
                waitlist_no=None,
                enrolled_count=claimed[0],
                capacity=claimed[1],
                duplicate=False,
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )

        with self.engine.begin() as conn:
            row = conn.execute(WAITLIST_SQL, params).first()
            if row is None:
                raise ActivityMissing(activity_id)
            waitlist_no = int(row.waitlist_seq)
            conn.execute(INSERT_WAITLISTED, {**params, "id": new_uuid(), "no": waitlist_no})

        return Result(
            status="waitlisted",
            member_id=member_id,
            waitlist_no=waitlist_no,
            enrolled_count=int(row.enrolled_count),
            capacity=int(row.capacity),
            duplicate=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )
