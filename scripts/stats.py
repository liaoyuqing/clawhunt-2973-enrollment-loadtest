"""延迟统计：分位数用线性插值，空样本返回 0，便于报告与测试复算。"""

from __future__ import annotations

from dataclasses import dataclass


def percentile(values: list[float], pct: float) -> float:
    """返回第 pct 百分位（0~100），与 numpy 的 linear 插值口径一致。"""
    if not values:
        return 0.0
    if pct <= 0:
        return min(values)
    if pct >= 100:
        return max(values)
    ordered = sorted(values)
    position = (len(ordered) - 1) * pct / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


@dataclass(frozen=True)
class LatencySummary:
    count: int
    p50: float
    p95: float
    p99: float
    max: float
    mean: float


def summarize(values: list[float]) -> LatencySummary:
    if not values:
        return LatencySummary(0, 0.0, 0.0, 0.0, 0.0, 0.0)
    return LatencySummary(
        count=len(values),
        p50=percentile(values, 50),
        p95=percentile(values, 95),
        p99=percentile(values, 99),
        max=max(values),
        mean=sum(values) / len(values),
    )
