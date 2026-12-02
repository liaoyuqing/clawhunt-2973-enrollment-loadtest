"""一致性检查脚本：正常库必须全通过，人为破坏的库必须报不通过。"""

from __future__ import annotations

from sqlalchemy import text

from app.models import new_uuid

from scripts.check_consistency import run_checks, render
from scripts.members import member_ids
from tests.test_capacity_atomic import _enroll_many


def _seed_full_activity(service) -> str:
    activity_id = service.create_activity("一致性检查", capacity=50)
    _enroll_many(service, activity_id, member_ids(200))
    return activity_id


def test_clean_run_passes_every_check(service, engine):
    activity_id = _seed_full_activity(service)
    report = run_checks(engine, activity_id, "测试库")
    assert report.passed, render(report)
    assert {c.code for c in report.checks} == {"C1", "C2", "C3", "C4", "C5", "C6", "C7"}


def test_oversell_in_database_is_detected(service, engine):
    """人为把计数改成 51：C1 与 C5 必须失败（反向对照）。"""
    activity_id = _seed_full_activity(service)
    with engine.begin() as connection:
        if engine.dialect.name == "sqlite":
            connection.execute(text("PRAGMA ignore_check_constraints = ON"))
        else:
            # PostgreSQL 不能临时关掉 CHECK：把约束摘掉再写越界值，写完立刻加回去
            connection.execute(
                text("ALTER TABLE activities DROP CONSTRAINT ck_activities_no_oversell")
            )
        connection.execute(
            text("UPDATE activities SET enrolled_count = 51 WHERE id = :aid"),
            {"aid": activity_id},
        )
    try:
        report = run_checks(engine, activity_id, "测试库")
    finally:
        if engine.dialect.name != "sqlite":
            # 把越界值改回合法值并把 CHECK 约束加回去，免得污染同一 schema 里的后续用例
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE activities SET enrolled_count = capacity WHERE id = :aid"),
                    {"aid": activity_id},
                )
                connection.execute(
                    text(
                        "ALTER TABLE activities ADD CONSTRAINT ck_activities_no_oversell "
                        "CHECK (enrolled_count <= capacity)"
                    )
                )
    failed = {c.code for c in report.checks if not c.passed}
    assert report.passed is False
    assert "C1" in failed and "C5" in failed


def test_broken_waitlist_number_is_detected(service, engine):
    """删掉一个候补记录：C3（序号连续）与 C6（计数器）必须失败。"""
    activity_id = _seed_full_activity(service)
    with engine.begin() as connection:
        connection.execute(
            text(
                "DELETE FROM enrollments WHERE activity_id = :aid AND waitlist_no = 7"
            ),
            {"aid": activity_id},
        )
    report = run_checks(engine, activity_id, "测试库")
    failed = {c.code for c in report.checks if not c.passed}
    assert "C3" in failed and "C6" in failed


def test_missing_activity_is_reported(engine):
    report = run_checks(engine, _missing_activity_id(engine), "测试库")
    assert report.passed is False
    assert report.checks[0].code == "C0"


def _missing_activity_id(engine) -> str:
    """构造一个库里不存在的活动编号：PostgreSQL 的主键是 UUID，随便写的字符串会在类型转换处报错。"""
    if engine.dialect.name == "sqlite":
        return "act-not-exist"
    return new_uuid()
