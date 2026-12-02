"""并发报名测试辅助：用闸门让全部线程在同一时刻出发，模拟“开抢”瞬间。"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


def enroll_concurrently(
    service: Any, activity_id: str, member_ids: list[str], workers: int = 32
) -> list[Any]:
    """所有工作线程在闸门处就位后同时发车；结果顺序与入参一一对应。"""
    gate = threading.Event()
    ready = threading.Barrier(workers, timeout=30)

    def task(member_id: str):
        index = member_ids.index(member_id)
        if index < workers:
            ready.wait(timeout=30)
            if index == 0:
                gate.set()
        gate.wait(timeout=30)
        return service.enroll(activity_id, member_id)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(task, member_ids))


def run_tasks(tasks: list[Callable[[], Any]], workers: int = 32) -> list[Any]:
    """在给定线程池里并发执行任务，用于路由层并发用例。"""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda fn: fn(), tasks))
