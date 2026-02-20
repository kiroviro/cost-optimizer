"""Correlate cost anomalies with CloudTrail infrastructure changes.

Pure functions only — no I/O, no API calls.
"""
from __future__ import annotations

from datetime import date

from aws_cost_optimizer.models import (
    SEVERITY_RANK,
    ChangeEvent,
    CorrelatedAnomaly,
    CostTrend,
)


def correlate_changes(
    trends: list[CostTrend],
    events_by_service: dict[str, list[ChangeEvent]],
    window_start: date,
    window_end: date,
) -> list[CorrelatedAnomaly]:
    """Pair each cost trend with the CloudTrail events that may explain it.

    Args:
        trends: Cost anomaly trends (typically filtered to MEDIUM/HIGH).
        events_by_service: Pre-fetched events keyed by CE service name.
        window_start: Start of the anomaly window (used for display).
        window_end: End of the anomaly window (used for display).

    Returns:
        List of CorrelatedAnomaly sorted by severity descending, then by
        delta_pct descending within each severity level.
    """
    correlated = [
        CorrelatedAnomaly(
            trend=trend,
            window_start=window_start,
            window_end=window_end,
            events=events_by_service.get(trend.service, []),
        )
        for trend in trends
    ]
    correlated.sort(key=lambda c: (-SEVERITY_RANK[c.trend.severity], -c.trend.delta_pct))
    return correlated
