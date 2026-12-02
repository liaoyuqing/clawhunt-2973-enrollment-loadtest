"""一键复跑：压测 -> 一致性检查 -> 生成 AC 状态日志。

用法：
  python scripts/run_all.py                                   # 默认 SQLite，报告写 reports/
  python scripts/run_all.py --base-url <服务地址> --db-url <库地址>   # 贴到一个已在跑的服务上
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
CHECKS = ROOT / "docs" / "checks"


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _value(text: str, label: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(label):
            return stripped.split(":", 1)[1].strip()
    return "未取得"


def write_ac_log(loadtest: str, consistency: str, generated_at: str) -> Path:
    CHECKS.mkdir(parents=True, exist_ok=True)
    enrolled = _value(loadtest, "报名成功数")
    capacity = _value(loadtest, "活动容量")
    p95 = _value(loadtest, "P95")
    p99 = _value(loadtest, "P99")
    error_rate = _value(loadtest, "错误率")
    verdict_ac1 = _value(consistency, "总体结论")
    passed_items = _value(consistency, "通过项数")
    cont = _value(loadtest, "序号是否连续")
    from_one = _value(loadtest, "序号是否从 1 起")
    dup = _value(loadtest, "序号重复个数")
    seq_max = _value(loadtest, "候补序号最大值")
    waitlist_count = _value(loadtest, "候补人数")
    rows = [
        "AC编号 | 状态项 | 期望值 | 实测值 | 证据文件",
        f"AC1 | 报名成功数等于容量 | 50 | 报名成功 {enrolled} 人（容量 {capacity}）；一致性检查总体结论：{verdict_ac1}，通过 {passed_items} | reports/consistency.txt ； reports/loadtest.txt",
        f"AC2 | 候补序号连续且不重复 | 1..{waitlist_count} 连续、无重复、从 1 开始 | 候补 {waitlist_count} 人，序号 1..{seq_max}；从 1 起={from_one}；连续={cont}；重复个数={dup} | reports/loadtest.txt ； 一致性检查 C3 行（reports/consistency.txt）",
        f"AC3 | 报告写明 P95 与错误率 | P95 有数值、错误率有百分比 | P95={p95} 毫秒；P99={p99} 毫秒；错误率={error_rate} | reports/loadtest.txt",
    ]
    path = CHECKS / "ac-states.log"
    path.write_text(
        "\n".join(["# 生成时间：" + generated_at, *rows]) + "\n", encoding="utf-8"
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="一键复跑压测与一致性检查")
    parser.add_argument("--base-url", default="", help="已在运行的报名服务地址；留空则自启动")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--window", type=float, default=10.0)
    parser.add_argument("--members", type=int, default=200)
    parser.add_argument("--capacity", type=int, default=50)
    parser.add_argument("--db-url", default="", help="一致性检查读取的库地址，默认与压测相同")
    parser.add_argument("--db-label", default="", help="报告中的数据库说明")
    args = parser.parse_args(argv)

    generated_at = time.strftime("%Y-%m-%d %H:%M:%S")
    load_args = [
        "scripts/loadtest.py",
        "--members", str(args.members),
        "--window", str(args.window),
        "--capacity", str(args.capacity),
    ]
    if args.base_url:
        load_args += ["--base-url", args.base_url]
    else:
        load_args += ["--launch", "--port", str(args.port)]
    if args.db_label:
        load_args += ["--db-label", args.db_label]
    load = _run(load_args)
    sys.stdout.reconfigure(encoding="utf-8")  # noqa: UP035 - Windows 控制台默认 GBK
    print(load.stdout)
    if load.returncode != 0:
        print(load.stderr)
        print("压测未通过，停止后续步骤")
        return load.returncode

    check_args = ["scripts/check_consistency.py"]
    if args.db_url:
        check_args += ["--db-url", args.db_url]
    elif not args.base_url:
        # 自启动模式：压测写的是仓库内的 data/loadtest.sqlite3，检查脚本也要读同一个库
        check_args += ["--db-url", "sqlite:///./data/loadtest.sqlite3"]
    if args.db_label:
        check_args += ["--db-label", args.db_label]
    check = _run(check_args)
    print(check.stdout)
    if check.returncode != 0:
        print(check.stderr)
    path = write_ac_log(load.stdout, check.stdout or "", generated_at)
    print(f"AC 状态日志已写入: {path.relative_to(ROOT)}")
    return check.returncode


if __name__ == "__main__":
    sys.exit(main())
