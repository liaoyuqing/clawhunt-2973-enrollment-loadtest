"""候补序号：连续、不重复、从 1 开始，并发下也不重号。"""

from __future__ import annotations

from sqlalchemy import text

from app.models import new_uuid

from scripts.members import member_ids
from tests.concurrency import enroll_concurrently


def test_waitlist_numbers_are_contiguous_under_concurrency(service, factory):
    activity_id = service.create_activity("候补并发", capacity=50)
    ids = member_ids(200)
    results = enroll_concurrently(service, activity_id, ids, workers=48)

    numbers = sorted(r.waitlist_no for r in results if r.status == "waitlisted")
    assert len(numbers) == 150
    assert numbers == list(range(1, 151)), "候补序号必须恰好是 1..150，连续且不重复"
    assert len(set(numbers)) == len(numbers)


def test_waitlist_starts_from_one_even_after_partial_fill(service):
    activity_id = service.create_activity("先报 3 人再满了", capacity=3)
    for member_id in member_ids(2):
        assert service.enroll(activity_id, member_id).status == "enrolled"
    assert service.enroll(activity_id, "M000003").status == "enrolled"
    first_wait = service.enroll(activity_id, "M000004")
    second_wait = service.enroll(activity_id, "M000005")
    assert first_wait.waitlist_no == 1
    assert second_wait.waitlist_no == 2


def test_unique_constraint_rejects_duplicate_waitlist_number(service, factory):
    """直接插入重号必须被数据库拒绝（反向对照）。"""
    import pytest
    from sqlalchemy.exc import IntegrityError

    activity_id = service.create_activity("重号对照", capacity=1)
    service.enroll(activity_id, "M000001")
    service.enroll(activity_id, "M000002")
    with factory() as session:
        with pytest.raises(IntegrityError):
            session.execute(
                text(
                    "INSERT INTO enrollments (id, activity_id, member_id, status, waitlist_no) "
                    "VALUES (:row, :aid, 'M000003', 'waitlisted', 1)"
                ),
                {"aid": activity_id, "row": new_uuid()},
            )
            session.commit()
        session.rollback()


def test_arrival_offsets_are_deterministic_and_distinct():
    from scripts.members import arrival_offsets

    first = arrival_offsets(200, 10.0, 2973)
    second = arrival_offsets(200, 10.0, 2973)
    assert first == second
    assert len(set(first)) == 200
    assert 0.0 <= min(first) and max(first) < 10.0
