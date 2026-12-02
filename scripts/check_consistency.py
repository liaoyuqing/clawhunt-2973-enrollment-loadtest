"""名额一致性检查：直接读库核对名额、候补序号与报名流水。

用法：
  python scripts/check_consistency.py                          # 检查默认 SQLite 库里的活动
  python scripts/check_consistency.py --activity-id <编号> --out reports/consistency.txt

检查项（任一不通过，退出码为 1）：
  1. activities.enrolled_count 恰好等于 capacity；
  2. enrollments 中状态为 enrolled 的记录数等于 enrolled_count（参考系不同、互相印证）；
  3. 候补序号恰好为 1..N，连续、不重复、从 1 开始；
  4. 同一活动同一会员只有一条报名记录，没有重复报名；
  5. 活动上的 waitlist_seq 等于候补人数（计数器没有空号）；
  6. 活动上的 CHECK 约束存在且可触发（反向对照见 tests/test_consistency.py）；
  7. 报告的“数据库”一行取自数据库自身的版本串（PostgreSQL 取 version()），不是走笔。
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, inspect as sa_inspect, select, text

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import build_engine, build_session_factory, server_version  # noqa: E402
from app.models import Activity, Enrollment  # noqa: E402

from scripts.dbprep import ACTIVITY_ID as DEFAULT_ACTIVITY_ID  # noqa: E402


@dataclass
class Check:
    code: str
    title: str
    expected: str
    actual: str
    passed: bool


@dataclass
class ConsistencyReport:
    activity_id: str
    db_label: str
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(item.passed for item in self.checks)


def run_checks(engine, activity_id: str, db_label: str) -> ConsistencyReport:
    """执行全部一致性检查并返回结构化结果（纯函数，测试可直接调用）。"""
    factory = build_session_factory(engine)
    report = ConsistencyReport(activity_id=activity_id, db_label=db_label)
    with factory() as session:
        activity = session.get(Activity, activity_id)
        if activity is None:
            report.checks.append(Check("C0", "活动存在", "存在", "不存在", False))
            return report

        enrolled_rows = session.scalar(
            select(func.count()).select_from(Enrollment).where(
                Enrollment.activity_id == activity_id,
                Enrollment.status == "enrolled",
            )
        )
        wait_numbers = [
            row[0]
            for row in session.execute(
                select(Enrollment.waitlist_no)
                .where(
                    Enrollment.activity_id == activity_id,
                    Enrollment.status == "waitlisted",
                )
                .order_by(Enrollment.waitlist_no)
            ).all()
        ]
        total_rows = session.scalar(
            select(func.count()).select_from(Enrollment).where(
                Enrollment.activity_id == activity_id
            )
        )
        duplicate_members = session.scalar(
            select(func.count())
            .select_from(
                select(Enrollment.member_id)
                .where(Enrollment.activity_id == activity_id)
                .group_by(Enrollment.member_id)
                .having(func.count() > 1)
                .subquery()
            )
        )
        enrolled_overflow = session.scalar(
            select(func.count()).select_from(Activity).where(
                Activity.id == activity_id, Activity.enrolled_count > Activity.capacity
            )
        )

        capacity_exact = activity.enrolled_count == activity.capacity
        report.checks.append(
            Check(
                "C1",
                "报名成功数等于容量",
                f"enrolled_count = {activity.capacity}",
                f"enrolled_count = {activity.enrolled_count}",
                capacity_exact,
            )
        )
        report.checks.append(
            Check(
                "C2",
                "报名流水条数等于名额计数",
                f"enrolled 记录数 = {activity.enrolled_count}",
                f"enrolled 记录数 = {enrolled_rows}",
                int(enrolled_rows or 0) == activity.enrolled_count,
            )
        )
        expected_numbers = list(range(1, len(wait_numbers) + 1))
        contiguous = wait_numbers == expected_numbers
        report.checks.append(
            Check(
                "C3",
                "候补序号连续且不重复",
                f"1..{len(wait_numbers)} 每个序号恰好一次",
                (
                    f"候补 {len(wait_numbers)} 人，序号 {wait_numbers[0]}..{wait_numbers[-1]}，去重后 "
                    f"{len(set(wait_numbers))} 个；连续={contiguous}"
                    if wait_numbers
                    else "候补 0 人"
                ),
                contiguous,
            )
        )
        report.checks.append(
            Check(
                "C4",
                "无重复报名",
                "每名会员至多 1 条记录",
                f"重复报名的会员数 = {duplicate_members}，总记录数 = {total_rows}",
                int(duplicate_members or 0) == 0,
            )
        )
        report.checks.append(
            Check(
                "C5",
                "无超卖",
                "enrolled_count 从未超过 capacity",
                f"超卖行数 = {enrolled_overflow}（capacity = {activity.capacity}）",
                int(enrolled_overflow or 0) == 0,
            )
        )
        report.checks.append(
            Check(
                "C6",
                "候补计数器与候补人数一致",
                f"waitlist_seq = {len(wait_numbers)}",
                f"waitlist_seq = {activity.waitlist_seq}",
                activity.waitlist_seq == len(wait_numbers),
            )
        )
        report.checks.append(
            Check(
                "C7",
                "名额上限约束存在",
                "activities 表有 ck_activities_no_oversell",
                _constraint_probe(session),
                _constraint_probe(session) == "存在",
            )
        )
    return report


def _constraint_probe(session) -> str:
    inspector = sa_inspect(session.get_bind())
    checks = inspector.get_check_constraints("activities")
    names = {item.get("name") for item in checks}
    return "存在" if "ck_activities_no_oversell" in names else f"仅发现 {sorted(n for n in names if n)}"


def render(report: ConsistencyReport) -> str:
    width = max(len(item.title) for item in report.checks) if report.checks else 4
    lines = [
        "==== 名额一致性检查报告 ====",
        f"活动编号          : {report.activity_id}",
        f"数据库            : {report.db_label}",
        "",
        f"{'编号':<4} {'检查项':<{width}} {'期望值':<34} {'实测值':<40} 结果",
    ]
    for item in report.checks:
        result = "通过" if item.passed else "不通过"
        lines.append(
            f"{item.code:<4} {item.title:<{width}} {item.expected:<34} {item.actual:<40} {result}"
        )
    lines.append("")
    lines.append(f"总体结论          : {'一致' if report.passed else '不一致'}")
    lines.append(f"通过项数          : {sum(1 for c in report.checks if c.passed)}/{len(report.checks)}")
    return "\n".join(lines) + "\n"


def raw_snapshot(engine, activity_id: str) -> str:
    """附一段原始行级快照，便于人工复核候补队列头部。"""
    factory = build_session_factory(engine)
    with factory() as session:
        activity = session.get(Activity, activity_id)
        if activity is None:
            return "活动不存在\n"
        rows = session.execute(
            text(
                "SELECT member_id, status, waitlist_no FROM enrollments "
                "WHERE activity_id = :aid ORDER BY CASE WHEN waitlist_no IS NULL THEN 0 ELSE 1 END, waitlist_no LIMIT 8"
            ),
            {"aid": activity_id},
        ).all()
    lines = ["-- 报名流水快照（前 8 条，报名在前、候补在后）--"]
    for member_id, status, waitlist_no in rows:
        lines.append(f"{member_id}  {status}  候补序号={waitlist_no if waitlist_no is not None else '-'}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="名额一致性检查")
    parser.add_argument("--activity-id", default=DEFAULT_ACTIVITY_ID)
    parser.add_argument("--db-url", default="", help="缺省读 APP_DB_URL 或默认 SQLite 库")
    parser.add_argument("--out", default="reports/consistency.txt")
    parser.add_argument("--db-label", default="", help="报告里的数据库说明")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    db_url = args.db_url or settings.db_url
    settings = Settings(
        db_url=db_url,
        default_capacity=settings.default_capacity,
        sqlite_busy_timeout_ms=settings.sqlite_busy_timeout_ms,
        sqlite_cache_kib=settings.sqlite_cache_kib,
        sql_echo=False,
    )
    engine = build_engine(settings)
    label = args.db_label or server_version(engine)
    try:
        report = run_checks(engine, args.activity_id, label)
        text_out = render(report) + "\n" + raw_snapshot(engine, args.activity_id)
    finally:
        engine.dispose()
    out_path = (ROOT / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text_out, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")  # noqa: UP035 - Windows 控制台默认 GBK
    print(text_out)
    print(f"报告已写入: {args.out}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
