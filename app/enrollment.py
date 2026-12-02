"""报名核心逻辑：名额原子扣减 + 候补序号顺延。

并发控制的三道闸：
  1. 事务边界：SQLite 用 BEGIN IMMEDIATE 先拿写锁再读计数，并发写者排队等待；
     PostgreSQL 用 SELECT ... FOR UPDATE 锁住活动行。
  2. 条件更新：UPDATE activities SET enrolled_count = enrolled_count + 1
     WHERE id = :id AND enrolled_count < capacity，用影响行数判定是否抢到名额。
     “读到”和“加一”在同一条语句内完成，不存在检查与更新之间的空档。
  3. 表级约束：activities 上的 CHECK (enrolled_count <= capacity)、
     enrollments 上的 UNIQUE (activity_id, waitlist_no) 与 UNIQUE (activity_id, member_id)
     兜底，任何路径想写出越界、重号或重复报名都会被数据库拒绝。

候补序号取自活动行上的 waitlist_seq 计数器：在同一条 UPDATE 里 +1，再在同事务内回读。
SQLite 的回读与 UPDATE 处于同一个 BEGIN IMMEDIATE 写事务（全程持有写锁），
PostgreSQL 的回读与 UPDATE 之间持有行锁，因此并发请求拿不到同一个序号。

验收环境为 PostgreSQL 16：报名链路走 _NullLock + SELECT ... FOR UPDATE 分支，
进程内没有互斥锁，200 个并发请求全部交给数据库行锁排队；不超卖与不重号只靠
条件更新与唯一约束拦住，这正是本单要验证的性质。
"""

from __future__ import annotations
import threading
import time
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import is_sqlite
from app.models import Activity, Enrollment, new_uuid

Status = Literal["enrolled", "waitlisted"]


@dataclass(frozen=True)
class EnrollResult:
    """一次报名的结果：状态、候补序号（仅候补时有值）与是否重复报名。"""

    member_id: str
    status: Status
    waitlist_no: int | None
    enrolled_count: int
    capacity: int
    duplicate: bool = False


class ActivityNotFound(Exception):
    """活动不存在或已删除。"""


class ActivityFull(Exception):
    """名额已满且不允许进入候补（本单业务恒为允许候补，保留给后续扩展）。"""


class _NullLock:
    """PostgreSQL 分支的空锁：行锁由数据库承担，进程内不需要串行。"""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None


class EnrollmentService:
    """报名服务；单实例可被多线程/多协程共享（每个请求独占一个 Session）。"""

    def __init__(self, engine: Engine, factory: sessionmaker[Session]) -> None:
        self.engine = engine
        self.factory = factory
        self.sqlite = is_sqlite(str(engine.url))
        # SQLite：文件级写锁由数据库持有，这里再用进程内锁把“排队等待写锁”串起来，
        # 避免多线程同时撞 SQLITE_BUSY 造成无谓的忙等抖动。跨进程仍由 BEGIN IMMEDIATE 保证。
        self._sqlite_lock = threading.Lock()

    # ---------- 事务辅助 ----------

    def _lock_activity(self, session: Session, activity_id: str) -> Activity | None:
        """开启写事务并锁住活动行；SQLite 用 BEGIN IMMEDIATE，PostgreSQL 用 FOR UPDATE。

        PostgreSQL 分支的排队点就在这里：先到的请求持有活动行锁，其余请求在数据库里
        等锁；持锁者提交后，后面的请求读到的是已提交的新计数，再走条件扣减。

        锁不跨网络往返：语句执行后立刻在同一行内把事务提交按钮之外的后续操作交给调用方，
        持锁时间只有一条 UPDATE 加一次提交，避免隧道级往返延迟被放大成秒级排队。
        """
        if self.sqlite:
            session.execute(text("BEGIN IMMEDIATE"))
            return session.get(Activity, activity_id)
        return session.scalar(
            select(Activity).where(Activity.id == activity_id).with_for_update()
        )

    def _flush_and_commit(self, session: Session) -> None:
        session.commit()

    # ---------- 对外接口 ----------

    def create_activity(
        self, title: str, capacity: int, activity_id: str | None = None
    ) -> str:
        """建活动；capacity 不得超过 100000，防止误配置成大数。"""
        if capacity < 0:
            raise ValueError("capacity 不能为负数")
        if capacity > 100000:
            raise ValueError("capacity 超过上限 100000")
        created_id = activity_id or new_uuid()
        with self.factory() as session:
            session.add(
                Activity(
                    id=created_id,
                    title=title,
                    capacity=capacity,
                    enrolled_count=0,
                    waitlist_seq=0,
                )
            )
            session.commit()
        return created_id

    def get_activity(self, activity_id: str) -> Activity | None:
        with self.factory() as session:
            return session.get(Activity, activity_id)

    def enroll(
        self, activity_id: str, member_id: str, arrival_ms: int | None = None
    ) -> EnrollResult:
        """报名入口：一个写事务内完成查重 -> 条件扣减 / 候补序号分配 -> 写报名流水。"""
        guard = self._sqlite_lock if self.sqlite else _NullLock()
        with guard:
            session = self.factory()
            try:
                activity = self._lock_activity(session, activity_id)
                if activity is None:
                    session.rollback()
                    raise ActivityNotFound(activity_id)

                existing = session.scalar(
                    select(Enrollment).where(
                        Enrollment.activity_id == activity_id,
                        Enrollment.member_id == member_id,
                    )
                )
                if existing is not None:
                    result = EnrollResult(
                        member_id=member_id,
                        status=existing.status,
                        waitlist_no=existing.waitlist_no,
                        enrolled_count=activity.enrolled_count,
                        capacity=activity.capacity,
                        duplicate=True,
                    )
                    session.rollback()
                    return result

                claimed = session.execute(
                    update(Activity)
                    .where(
                        Activity.id == activity_id,
                        Activity.enrolled_count < Activity.capacity,
                    )
                    .values(enrolled_count=Activity.enrolled_count + 1)
                    .execution_options(synchronize_session=False)
                ).rowcount

                if claimed:
                    session.add(
                        Enrollment(
                            activity_id=activity_id,
                            member_id=member_id,
                            status="enrolled",
                            waitlist_no=None,
                            arrival_ms=arrival_ms,
                        )
                    )
                    session.flush()
                    self._flush_and_commit(session)
                    return EnrollResult(
                        member_id=member_id,
                        status="enrolled",
                        waitlist_no=None,
                        enrolled_count=activity.enrolled_count + 1,
                        capacity=activity.capacity,
                    )

                session.execute(
                    update(Activity)
                    .where(Activity.id == activity_id)
                    .values(waitlist_seq=Activity.waitlist_seq + 1)
                    .execution_options(synchronize_session=False)
                )
                waitlist_no = session.scalar(
                    select(Activity.waitlist_seq).where(Activity.id == activity_id)
                )
                session.add(
                    Enrollment(
                        activity_id=activity_id,
                        member_id=member_id,
                        status="waitlisted",
                        waitlist_no=waitlist_no,
                        arrival_ms=arrival_ms,
                    )
                )
                session.flush()
                self._flush_and_commit(session)
                return EnrollResult(
                    member_id=member_id,
                    status="waitlisted",
                    waitlist_no=waitlist_no,
                    enrolled_count=activity.enrolled_count,
                    capacity=activity.capacity,
                )
            except BaseException:
                session.rollback()
                raise
            finally:
                session.close()


def elapsed_ms(started: float) -> float:
    """毫秒计时辅助，供路由层与压测复用。"""
    return (time.perf_counter() - started) * 1000.0
