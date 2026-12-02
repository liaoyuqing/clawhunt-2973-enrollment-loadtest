"""固定 200 个虚构会员与可复现的到达时刻。

不依赖 random 模块：会员 id 是 M000001~M000200 的定序编号，到达偏移由同余式给出，
任何机器、任何 Python 3.11+ 版本跑出来的顺序完全一致。
"""

from __future__ import annotations


def member_ids(count: int = 200) -> list[str]:
    """按编号升序返回会员 id 列表。"""
    return [f"M{index:06d}" for index in range(1, count + 1)]


def arrival_offsets(count: int = 200, window_seconds: float = 10.0, seed: int = 2973) -> list[float]:
    """每个会员在窗口内的发车时刻（秒，升序）。

    同余式 offset_ms = ((i + 1) * 7919 + seed) mod window_ms，7919 为素数且与 10000 互质，
    因此 200 个偏移两两不同；取模后再整体排序，就是“谁先谁后”的固定剧本。
    """
    if count <= 0:
        return []
    window_ms = max(1, int(round(window_seconds * 1000)))
    multiplier = 7919
    offsets = [((index + 1) * multiplier + seed) % window_ms for index in range(count)]
    return sorted(value / 1000.0 for value in offsets)

def arrival_groups(count: int = 200, window_seconds: float = 10.0, batch: int = 50) -> list[int]:
    """把会员按到达先后切成若干组，每组的到达时刻取组内最早的那一个。

    剧本仍然是上面的同余式，会员的先后次序不变；分组只是把「同一批到点的人」放进同一次
    并发调用里。组大小 batch 固定，200 人、batch=50 时恰好 4 组，第 g 组覆盖
    M000001~M000050 中按到达次序排第 50*g+1 到第 50*(g+1) 的会员。
    """
    if batch <= 0:
        raise ValueError("batch 必须为正整数")
    return [index // batch for index in range(count)]


def batch_members(count: int = 200, window_seconds: float = 10.0, seed: int = 2973, batch: int = 50) -> list[list[str]]:
    """返回按到达次序分好的会员组，组内保持到达先后。"""
    ids = member_ids(count)
    offsets = arrival_offsets(count, window_seconds, seed)
    order = sorted(range(count), key=lambda index: offsets[index])
    return [
        [ids[index] for index in order[start:start + batch]]
        for start in range(0, count, batch)
    ]