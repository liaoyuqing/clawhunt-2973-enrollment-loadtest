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
