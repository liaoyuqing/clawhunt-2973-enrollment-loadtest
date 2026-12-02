"""并发报名测试辅助：用闸门让全部工作线程在同一时刻出发，模拟“开抢”瞬间。"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


def _burst(service: Any, activity_id: str, ids: list[str]) -> dict[str, Any]:
    """一波：len(ids) 个线程全部在闸门处就位后同时发车，等这一波全部结束再返回。"""

    gate = threading.Event()
    results: dict[str, Any] = {}
    lock = threading.Lock()

    def task(member_id: str) -> None:
        gate.wait(timeout=120)
        result = service.enroll(activity_id, member_id)
        with lock:
            results[member_id] = result

    threads = [threading.Thread(target=task, args=(member_id,)) for member_id in ids]
    for thread in threads:
        thread.start()
    gate.set()
    for thread in threads:
        thread.join(180)
        if thread.is_alive():
            raise TimeoutError(f"会员 {thread.name} 的报名线程 180 秒内没有结束")
    if len(results) != len(ids):
        raise RuntimeError(f"本波 {len(ids)} 个请求只收到 {len(results)} 个结果")
    return results


def enroll_concurrently(
    service: Any, activity_id: str, member_ids: list[str], workers: int = 32
) -> list[Any]:
    """按波次并发报名：每波 workers 个线程同时开抢，结果顺序与入参一一对应。

    分波是为了不把数据库连接池一次性打满——排队应当发生在数据库行锁上，
    而不是线程在应用层等一个空闲连接。
    """

    ordered = list(member_ids)
    collected: dict[str, Any] = {}
    for start in range(0, len(ordered), workers):
        wave = ordered[start : start + workers]
        collected.update(_burst(service, activity_id, wave))
    return [collected[member_id] for member_id in ordered]


def run_tasks(tasks: list[Callable[[], Any]], workers: int = 32) -> list[Any]:
    """在给定线程池里并发执行任务，用于路由层并发用例。"""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda fn: fn(), tasks))