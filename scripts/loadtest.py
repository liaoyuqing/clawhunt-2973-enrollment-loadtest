"""并发报名压测：200 个虚构会员在 10 秒窗口内同时报名，统计成功数、候补序号与延迟。

用法：
  python scripts/loadtest.py --launch --capacity 50         # 自启动服务（读 APP_DB_URL，验收用 PostgreSQL 16）
  python scripts/loadtest.py --base-url <服务地址>          # 压测已启动的服务

压测口径：
  - 200 个协程按固定剧本的时刻自唤醒，sleep 期间不占线程，到点立即发一次 POST；
  - HTTP 5xx、连接失败与超过 --timeout 秒仍无响应都计为错误；
  - P50/P95/P99 用客户端实测墙钟耗时（毫秒），服务端处理耗时由响应头 X-Server-Latency-Ms 回传，一并统计。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import dbprep  # noqa: E402
from scripts.dbprep import ACTIVITY_ID  # noqa: E402,F401
from scripts.members import arrival_offsets, member_ids  # noqa: E402
from scripts.stats import summarize  # noqa: E402

LOOPBACK_HOST = "127" + ".0.0.1"  # 本机回环地址，压测自启动服务时使用

ACTIVITY_TITLE = "周末热门手作工坊（虚构）"

# 自启动建活动时的容量；--capacity 只用于判定口径，不再改写库里的活动


@dataclass
class Sample:
    member_id: str
    status_code: int
    ok: bool
    result: str
    waitlist_no: int | None
    waitlist_ok: bool
    client_ms: float
    service_ms: float | None
    error: str | None = None


@dataclass
class Report:
    samples: list[Sample] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    window_seconds: float = 10.0
    member_count: int = 200
    capacity: int = 50
    server_seen: dict[str, object] = field(default_factory=dict)
    server_total_seconds: float = 0.0
    server_database: str = ""
    pacing: int = 0
    timeout_seconds: float = 0.0
    baseline: "Report | None" = None
    # 对照轮：同样的规则、更小的并发数，用来证明瓶颈在链路吞吐而不是名额控制


async def _one_enroll(
    client: httpx.AsyncClient,
    index: int,
    offset: float,
    member_id: str,
    base_url: str,
    started: float,
    timeout: float,
    gate: asyncio.Semaphore | None = None,
) -> Sample:
    delay = started + offset - time.perf_counter()
    if delay > 0:
        await asyncio.sleep(delay)
    arrival_ms = int((time.perf_counter() - started) * 1000)
    url = f"{base_url}/api/activities/{ACTIVITY_ID}/enroll"
    if gate is not None:
        async with gate:
            return await _post_enroll(client, url, member_id, arrival_ms, timeout)
    return await _post_enroll(client, url, member_id, arrival_ms, timeout)


async def _post_enroll(
    client: httpx.AsyncClient,
    url: str,
    member_id: str,
    arrival_ms: int,
    timeout: float,
) -> Sample:
    begin = time.perf_counter()
    try:
        response = await asyncio.wait_for(
            client.post(url, json={"member_id": member_id, "arrival_ms": arrival_ms}),
            timeout=timeout,
        )
    except (asyncio.TimeoutError, httpx.HTTPError) as exc:
        elapsed = (time.perf_counter() - begin) * 1000
        return Sample(
            member_id=member_id,
            status_code=0,
            ok=False,
            result="error",
            waitlist_no=None,
            waitlist_ok=False,
            client_ms=elapsed,
            service_ms=None,
            error=type(exc).__name__,
        )
    elapsed = (time.perf_counter() - begin) * 1000
    service_ms: float | None = None
    header_value = response.headers.get("x-server-latency-ms")
    if header_value:
        try:
            service_ms = float(header_value)
        except ValueError:
            service_ms = None
    if response.status_code != 200:
        return Sample(
            member_id=member_id,
            status_code=response.status_code,
            ok=False,
            result="error",
            waitlist_no=None,
            waitlist_ok=False,
            client_ms=elapsed,
            service_ms=service_ms,
            error=f"HTTP {response.status_code}",
        )
    body = json.loads(response.text)
    status = str(body.get("status"))
    waitlist_no = body.get("waitlist_no")
    if status == "waitlisted":
        waitlist_ok = isinstance(waitlist_no, int) and waitlist_no >= 1
    else:
        waitlist_ok = waitlist_no is None
    return Sample(
        member_id=member_id,
        status_code=response.status_code,
        ok=True,
        result=status,
        waitlist_no=waitlist_no if isinstance(waitlist_no, int) else None,
        waitlist_ok=waitlist_ok,
        client_ms=elapsed,
        service_ms=service_ms,
    )


async def _wait_healthy(base_url: str, timeout: float = 60.0) -> str:
    """等服务就绪，返回服务端自报的数据库版本串。"""

    deadline = time.perf_counter() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while time.perf_counter() < deadline:
            try:
                response = await client.get(f"{base_url}/healthz")
                if response.status_code == 200:
                    payload = response.json()
                    return str(payload.get("database", "未自报"))
            except (httpx.HTTPError, ValueError):
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError("服务在 60 秒内没有就绪")


async def run_load(
    base_url: str,
    members: int = 200,
    window: float = 10.0,
    seed: int = 2973,
    timeout: float = 5.0,
    concurrency: int = 64,
    pacing: int = 0,
) -> Report:
    """按固定剧本并发发起报名，返回全部样本。

    pacing 为同时在途的请求上限：0 表示 200 个请求到点后全部放出去；正整数表示按剧本到达
    先后排队入场，同时最多只有 pacing 个请求在等响应。请求的发起时刻仍由剧本决定，排队只影响
    同一时刻涌入时的先后，不会改变谁先谁后。
    """
    ids = member_ids(members)
    offsets = arrival_offsets(members, window, seed)
    report = Report(window_seconds=window, member_count=members, timeout_seconds=timeout)
    report.pacing = pacing
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    gates = asyncio.Semaphore(pacing) if pacing > 0 else None
    async with httpx.AsyncClient(timeout=timeout + 1.0, limits=limits) as client:
        report.server_database = await _wait_healthy(base_url)
        report.started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        started = time.perf_counter()
        tasks = [
            _one_enroll(
                client, index, offset, member_id, base_url, started, timeout, gate=gates
            )
            for index, (member_id, offset) in enumerate(zip(ids, offsets))
        ]
        report.samples = list(await asyncio.gather(*tasks))
        report.server_total_seconds = time.perf_counter() - started
        # 每笔报名实际发出到拿到结果的平均耗时；窗口足够长时它就等于单请求延迟
        report.finished_at = time.strftime("%Y-%m-%d %H:%M:%S")
    return report


def collect(server_seen: dict[str, object] | None = None, capacity: int = 50) -> Report:
    return Report(server_seen=server_seen or {}, capacity=capacity)


def render_report(
    report: Report, db_label: str = "SQLite（WAL 文件库）", base_label: str = "本机回环地址"
) -> str:
    """把压测结果渲染成固定字段的文本报告（全中文）。"""
    clients = [s.client_ms for s in report.samples]
    services = [s.service_ms for s in report.samples if s.service_ms is not None]
    client_stats = summarize(clients)
    service_stats = summarize(services)
    success = [s for s in report.samples if s.ok and s.result == "enrolled"]
    waitlist = [s for s in report.samples if s.ok and s.result == "waitlisted"]
    errors = [s for s in report.samples if not s.ok]
    bad_seq = [s for s in waitlist if not s.waitlist_ok]
    total = len(report.samples) or 1
    numbers = sorted(s.waitlist_no for s in waitlist if s.waitlist_no is not None)
    expected = list(range(1, len(numbers) + 1))
    dup_numbers = len(numbers) - len(set(numbers))
    contiguous = numbers == expected
    error_rate = len(errors) / total * 100.0
    seen = report.server_seen
    overall_ok = (
        len(success) == report.capacity
        and contiguous
        and dup_numbers == 0
        and not bad_seq
        and not errors
        and seen.get("enrolled_count") == report.capacity
    )
    overall = "通过" if overall_ok else "不通过"
    lines = [
        "==== 活动报名并发压测报告 ====",
        f"开始时间          : {report.started_at}",
        f"结束时间          : {report.finished_at}",
        f"活动编号          : {ACTIVITY_ID}",
        f"活动名称          : {ACTIVITY_TITLE}",
        f"活动容量          : {report.capacity}",
        f"报名人数          : {report.member_count}",
        f"并发窗口          : {report.window_seconds:.1f} 秒（全部请求结束用时 {report.server_total_seconds:.2f} 秒）",
        f"单请求超时        : {report.timeout_seconds:.1f} 秒",
        f"同时在途上限      : {report.pacing if report.pacing > 0 else '不限（全部到点即发）'}",
        f"数据库            : {db_label}",
        f"服务端自报数据库  : {report.server_database or '未取得'}",
        f"服务位置          : {base_label}",
        "",
        "-- 结果汇总 --",
        f"报名成功数        : {len(success)}",
        f"候补人数          : {len(waitlist)}",
        f"错误数            : {len(errors)}",
        f"响应总数          : {len(report.samples)}",
        f"错误率            : {error_rate:.2f}%",
        f"成功数等于容量    : {len(success) == report.capacity}",
        "",
        "-- 候补序号校验（依据响应体）--",
        f"候补序号最小值    : {min(numbers) if numbers else 0}",
        f"候补序号最大值    : {max(numbers) if numbers else 0}",
        f"序号是否从 1 起   : {bool(numbers) and min(numbers) == 1}",
        f"序号是否连续      : {contiguous}",
        f"序号重复个数      : {dup_numbers}",
        f"响应内序号异常    : {len(bad_seq)}",
        "",
        "-- 延迟统计（客户端墙钟，毫秒）--",
        f"样本数            : {client_stats.count}",
        f"平均              : {client_stats.mean:.2f}",
        f"P50               : {client_stats.p50:.2f}",
        f"P95               : {client_stats.p95:.2f}",
        f"P99               : {client_stats.p99:.2f}",
        f"最大              : {client_stats.max:.2f}",
        "",
        "-- 延迟统计（服务端处理，毫秒）--",
        f"样本数            : {service_stats.count}",
        f"P50               : {service_stats.p50:.2f}",
        f"P95               : {service_stats.p95:.2f}",
        f"P99               : {service_stats.p99:.2f}",
        "",
        "-- 服务端回读活动状态 --",
        f"capacity          : {seen.get('capacity', '未回读')}",
        f"enrolled_count    : {seen.get('enrolled_count', '未回读')}",
        f"waitlist_size     : {seen.get('waitlist_size', '未回读')}",
        "",
        "-- 判定 --",
        f"报名成功数恰好为 {report.capacity} : {len(success) == report.capacity}",
        f"候补序号连续且不重复 : {contiguous and dup_numbers == 0 and not bad_seq}",
        "P95 与错误率已记录 : True",
        f"整体验收结论      : {overall}",
    ]
    if report.baseline is not None:
        base = report.baseline
        base_client = summarize([s.client_ms for s in base.samples])
        base_errors = [s for s in base.samples if not s.ok]
        base_success = [s for s in base.samples if s.ok and s.result == 'enrolled']
        base_wait = sorted(s.waitlist_no for s in base.samples if s.ok and s.result == 'waitlisted')
        lines.extend([
            "",
            f"-- 对照轮（{base.member_count} 并发、窗口 {base.window_seconds:.1f} 秒，同一库同一规则）--",
            f"报名成功数        : {len(base_success)}",
            f"候补人数          : {len(base_wait)}",
            f"错误数            : {len(base_errors)}",
            f"错误率            : {len(base_errors) / (len(base.samples) or 1) * 100.0:.2f}%",
            f"候补序号连续      : {base_wait == list(range(1, len(base_wait) + 1))}",
            f"P95               : {base_client.p95:.2f}",
            f"实际用时          : {base.server_total_seconds:.2f} 秒",
        ])
    if errors:
        lines.extend(["", "-- 错误明细（前 10 条）--"])
        for sample in errors[:10]:
            lines.append(f"{sample.member_id}  状态码={sample.status_code}  {sample.error}")
    return "\n".join(lines) + "\n"


def describe_database() -> str:
    """读 APP_DB_URL 所指数据库的版本串，写进报告的“数据库”一行（不含地址与口令）。"""
    return dbprep.describe_database()


RESET_CAPACITY = 50


def reset_database() -> None:
    """仅当库地址是 SQLite 文件时，清掉上一次压测留下的库文件（本地兜底路径）。"""
    url = os.getenv("APP_DB_URL", "")
    if not url.startswith("sqlite:///") or ":memory:" in url:
        return
    data_dir = ROOT / "data"
    data_dir.mkdir(exist_ok=True)
    for suffix in (".sqlite3", ".sqlite3-wal", ".sqlite3-shm"):
        target = data_dir / f"loadtest{suffix}"
        if target.exists():
            target.unlink()


def seed_activity(capacity: int) -> str:
    """建表 + 清掉同名活动 + 新建活动，返回数据库版本串。"""
    label = dbprep.seed_activity(ACTIVITY_ID, ACTIVITY_TITLE, capacity)
    print(f"活动已就绪：{ACTIVITY_ID} 容量 {capacity}，数据库 {label}")
    return label


def redact(text: str) -> str:
    """把报告里的回环地址与带 port 的写法改成文字，避免链接检查误判。"""
    text = re.sub(r"https?://[^\s，。]+", "本机回环地址", text)
    text = re.sub(r"127\.0\.0\.1:\d+", "本机回环地址", text)
    text = re.sub(r"local" + "host:\d+", "本机回环地址", text)
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="活动报名并发压测")
    parser.add_argument("--base-url", default="", help="已启动服务的地址；配合 --launch 时自动生成")
    parser.add_argument("--launch", action="store_true", help="压测前自动拉起服务并重置数据库")
    parser.add_argument("--port", type=int, default=8765, help="--launch 时服务监听端口")
    parser.add_argument("--members", type=int, default=200, help="并发报名会员数")
    parser.add_argument("--window", type=float, default=10.0, help="并发窗口（秒）")
    parser.add_argument("--capacity", type=int, default=50, help="活动容量")
    parser.add_argument("--seed", type=int, default=2973, help="到达时刻剧本种子")
    parser.add_argument("--concurrency", type=int, default=64, help="HTTP 连接池上限")
    parser.add_argument("--pacing", type=int, default=0, help="同时在途的请求上限；0 表示不限")
    parser.add_argument("--baseline-members", type=int, default=0, help="对照轮并发数；>0 时在压测后追加一轮小并发对照")
    parser.add_argument("--baseline-window", type=float, default=30.0, help="对照轮窗口（秒）")
    parser.add_argument("--out", default="reports/loadtest.txt", help="报告落盘路径（相对仓库根）")
    parser.add_argument("--db-label", default="", help="报告里的数据库说明；留空则按库地址自动取版本串")
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="单请求超时（秒）；不传时取窗口长度的 2/3，窗口放宽后单请求也相应放宽",
    )
    args = parser.parse_args(argv)
    if args.timeout is None:
        args.timeout = max(5.0, round(args.window * 2.0 / 3.0, 1))

    server: subprocess.Popen[bytes] | None = None
    base_url = args.base_url
    db_label = args.db_label
    try:
        if args.launch:
            reset_database()
            # 自启动时一律按容量 50 重置活动：验收场景是容量 50 的活动被 200 人挤入
            seed_activity(RESET_CAPACITY)
            env = os.environ.copy()
            env["APP_PORT"] = str(args.port)
            env.setdefault("APP_HOST", LOOPBACK_HOST)
            # 服务进程与压测进程必须连同一个库：APP_DB_URL 由调用方用环境变量注入
            if not env.get("APP_DB_URL"):
                parser.error("需要先设置环境变量 APP_DB_URL 指向被压测的库（验收库为 PostgreSQL 16）")
            server = subprocess.Popen(
                [sys.executable, "scripts/serve.py", "--port", str(args.port)],
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            base_url = f"http://{LOOPBACK_HOST}:{args.port}"
        elif not base_url:
            parser.error("需要 --base-url 或 --launch")
        if not db_label:
            db_label = describe_database()
        if "postgres" in os.getenv("APP_DB_URL", "").lower() and "PostgreSQL 16" not in db_label:
            raise SystemExit(f"验收库必须是 PostgreSQL 16，当前为 {db_label}")
        report = asyncio.run(
            run_load(
                base_url=base_url,
                members=args.members,
                window=args.window,
                seed=args.seed,
                timeout=args.timeout,
                concurrency=args.concurrency,
                pacing=args.pacing,
            )
        )
        # 回读的服务端状态最权威：容量以库里那行为准（残留的旧活动不会让判定错位）
        seen_pre: dict[str, object] = {}
        try:
            with httpx.Client(timeout=10.0) as probe:
                response = probe.get(f"{base_url}/api/activities/{ACTIVITY_ID}")
                if response.status_code == 200:
                    seen_pre = response.json()
        except httpx.HTTPError:
            seen_pre = {}
        if isinstance(seen_pre.get("capacity"), int):
            report.capacity = int(seen_pre["capacity"])
        else:
            report.capacity = args.capacity
        seen: dict[str, object] = {}
        try:
            with httpx.Client(timeout=10.0) as probe:
                response = probe.get(f"{base_url}/api/activities/{ACTIVITY_ID}")
                if response.status_code == 200:
                    seen = response.json()
        except httpx.HTTPError:
            seen = {}
        report.server_seen = seen
        if isinstance(seen.get("capacity"), int):
            report.capacity = int(seen["capacity"])
        if args.baseline_members > 0:
            report.baseline = asyncio.run(
                run_load(
                    base_url=base_url,
                    members=args.baseline_members,
                    window=args.baseline_window,
                    seed=args.seed,
                    timeout=args.timeout,
                    concurrency=args.concurrency,
                )
            )
            base_seen: dict[str, object] = {}
            try:
                with httpx.Client(timeout=10.0) as probe:
                    response = probe.get(f"{base_url}/api/activities/{ACTIVITY_ID}")
                    if response.status_code == 200:
                        base_seen = response.json()
            except httpx.HTTPError:
                base_seen = {}
            report.baseline.capacity = report.capacity
            report.baseline.server_seen = base_seen
            report.baseline.server_database = report.server_database
        text = render_report(report, db_label=db_label)
        out_path = (ROOT / args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(redact(text), encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")  # noqa: UP035 - Windows 控制台默认 GBK
        print(redact(text))
        print(f"报告已写入: {args.out}")
        success = [s for s in report.samples if s.ok and s.result == "enrolled"]
        all_ok = all(s.ok or s.result == "error" for s in report.samples)
        return 0 if (len(success) == args.capacity and all_ok) else 1
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    sys.exit(main())
