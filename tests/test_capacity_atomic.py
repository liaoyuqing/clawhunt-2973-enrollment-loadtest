"""容量扣减原子性：并发写入下名额不多不少。"""

from __future__ import annotations

import pytest

from app.models import new_uuid
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.models import Activity, Enrollment
from scripts.members import member_ids
from tests.concurrency import enroll_concurrently


def _enroll_many(service, activity_id: str, ids: list[str], workers: int = 32) -> list:
    return enroll_concurrently(service, activity_id, ids, workers)


def test_concurrent_enroll_never_oversells(service, factory):
    """200 个会员同时抢 50 个名额：成功恰好 50，候补恰好 150。"""
    activity_id = service.create_activity("并发报名活动", capacity=50)
    results = _enroll_many(service, activity_id, member_ids(200))

    enrolled = [r for r in results if r.status == "enrolled"]
    waitlisted = [r for r in results if r.status == "waitlisted"]
    assert len(enrolled) == 50, f"成功数 {len(enrolled)} 不等于容量 50（出现超卖或丢单）"
    assert len(waitlisted) == 150

    with factory() as session:
        activity = session.get(Activity, activity_id)
        assert activity.enrolled_count == 50
        assert activity.waitlist_seq == 150
        enrolled_rows = session.scalar(
            select(func.count()).select_from(Enrollment).where(
                Enrollment.activity_id == activity_id, Enrollment.status == "enrolled"
            )
        )
        assert enrolled_rows == 50


def test_conditional_update_blocks_extra_claim(service, factory):
    """满额后再发条件更新，影响行数为 0：原子扣减语句本身拒绝第 51 个名额。"""
    activity_id = service.create_activity("只有 1 个名额", capacity=1)
    first = service.enroll(activity_id, "M000001")
    assert first.status == "enrolled"

    with factory() as session:
        rowcount = session.execute(
            update(Activity)
            .where(Activity.id == activity_id, Activity.enrolled_count < Activity.capacity)
            .values(enrolled_count=Activity.enrolled_count + 1)
        ).rowcount
        session.commit()
    assert rowcount == 0


def test_database_check_constraint_rejects_oversell(service, factory):
    """绕过业务代码直接写越界值，数据库 CHECK 约束必须拒绝（反向对照）。"""
    activity_id = service.create_activity("约束对照", capacity=2)
    with factory() as session:
        with pytest.raises(IntegrityError):
            session.execute(
                update(Activity)
                .where(Activity.id == activity_id)
                .values(enrolled_count=3)
            )
            session.commit()
        session.rollback()


def test_same_member_twice_is_not_double_counted(service):
    activity_id = service.create_activity("重复报名", capacity=5)
    first = service.enroll(activity_id, "M000009")
    second = service.enroll(activity_id, "M000009")
    assert first.status == "enrolled" and first.duplicate is False
    assert second.duplicate is True and second.status == "enrolled"
    assert service.get_activity(activity_id).enrolled_count == 1


def test_zero_capacity_puts_everyone_on_waitlist(service):
    activity_id = service.create_activity("零名额", capacity=0)
    results = [service.enroll(activity_id, member_id) for member_id in member_ids(5)]
    assert all(r.status == "waitlisted" for r in results)
    assert [r.waitlist_no for r in results] == [1, 2, 3, 4, 5]


def test_unknown_activity_raises(service):
    from app.enrollment import ActivityNotFound

    missing = "act-missing" if service.sqlite else new_uuid()
    with pytest.raises(ActivityNotFound):
        service.enroll(missing, "M000001")
