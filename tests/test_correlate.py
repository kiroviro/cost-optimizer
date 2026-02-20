"""Unit tests for the correlate analyzer — no AWS calls required."""
from datetime import date, datetime, timezone

import pytest

from aws_cost_optimizer.analyzers.correlate import correlate_changes
from aws_cost_optimizer.models import (
    SEVERITY_RANK,
    ChangeEvent,
    CorrelatedAnomaly,
    CostTrend,
    Severity,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _trend(
    service: str = "Amazon EC2",
    current: float = 500.0,
    prior: float = 200.0,
    delta: float = 150.0,
    severity: Severity = Severity.HIGH,
) -> CostTrend:
    return CostTrend(
        service=service,
        current_cost=current,
        prior_cost=prior,
        delta_pct=delta,
        severity=severity,
    )


def _event(
    event_name: str = "RunInstances",
    username: str = "terraform",
    days_ago: int = 1,
    resources: list[str] | None = None,
) -> ChangeEvent:
    dt = datetime(2025, 1, 15 - days_ago, 12, 0, 0, tzinfo=timezone.utc)
    return ChangeEvent(
        event_time=dt,
        event_name=event_name,
        username=username,
        resources=resources or ["i-0123456789abcdef0"],
    )


_WINDOW = (date(2025, 1, 10), date(2025, 1, 17))


def _run(
    trends: list[CostTrend] | None = None,
    events_by_service: dict[str, list[ChangeEvent]] | None = None,
) -> list[CorrelatedAnomaly]:
    start, end = _WINDOW
    return correlate_changes(
        trends=trends or [],
        events_by_service=events_by_service or {},
        window_start=start,
        window_end=end,
    )


# ---------------------------------------------------------------------------
# correlate_changes — basic correctness
# ---------------------------------------------------------------------------

class TestCorrelateChanges:
    def test_empty_trends_returns_empty(self) -> None:
        assert _run() == []

    def test_trend_with_matching_events(self) -> None:
        t = _trend(service="Amazon EC2")
        evts = [_event("RunInstances")]
        result = _run([t], {"Amazon EC2": evts})
        assert len(result) == 1
        assert result[0].trend is t
        assert result[0].events == evts

    def test_trend_with_no_events(self) -> None:
        result = _run([_trend(service="Amazon EC2")], {})
        assert result[0].events == []

    def test_window_passed_through(self) -> None:
        result = _run([_trend()])
        start, end = _WINDOW
        assert result[0].window_start == start
        assert result[0].window_end == end

    def test_unknown_service_gets_empty_events(self) -> None:
        # Service not in events_by_service → empty list, no crash
        t = _trend(service="Amazon Foo")
        result = _run([t], {"Amazon EC2": [_event()]})
        assert result[0].events == []

    def test_multiple_trends_all_included(self) -> None:
        trends = [
            _trend("Amazon EC2", severity=Severity.HIGH),
            _trend("Amazon RDS", severity=Severity.MEDIUM),
        ]
        result = _run(trends, {})
        assert len(result) == 2


# ---------------------------------------------------------------------------
# correlate_changes — sorting
# ---------------------------------------------------------------------------

class TestSorting:
    def test_high_before_medium(self) -> None:
        trends = [
            _trend("Amazon RDS", severity=Severity.MEDIUM, delta=200.0),
            _trend("Amazon EC2", severity=Severity.HIGH, delta=50.0),
        ]
        result = _run(trends)
        assert result[0].trend.severity == Severity.HIGH
        assert result[1].trend.severity == Severity.MEDIUM

    def test_within_severity_sorted_by_delta_desc(self) -> None:
        trends = [
            _trend("Amazon EC2", severity=Severity.HIGH, delta=50.0),
            _trend("Amazon RDS", severity=Severity.HIGH, delta=200.0),
            _trend("AWS Lambda", severity=Severity.HIGH, delta=100.0),
        ]
        result = _run(trends)
        deltas = [c.trend.delta_pct for c in result]
        assert deltas == sorted(deltas, reverse=True)

    def test_low_severity_sorted_after_medium_and_high(self) -> None:
        trends = [
            _trend("Amazon EC2", severity=Severity.LOW, delta=10.0),
            _trend("Amazon RDS", severity=Severity.MEDIUM, delta=30.0),
            _trend("AWS Lambda", severity=Severity.HIGH, delta=60.0),
        ]
        result = _run(trends)
        assert result[0].trend.severity == Severity.HIGH
        assert result[1].trend.severity == Severity.MEDIUM
        assert result[2].trend.severity == Severity.LOW

    def test_equal_severity_and_delta_stable(self) -> None:
        # Should not raise even when all keys are equal
        trends = [_trend("Amazon EC2"), _trend("Amazon EC2")]
        result = _run(trends)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# correlate_changes — event passthrough
# ---------------------------------------------------------------------------

class TestEventPassthrough:
    def test_multiple_events_preserved(self) -> None:
        evts = [_event("RunInstances"), _event("StartInstances", days_ago=2)]
        result = _run([_trend()], {"Amazon EC2": evts})
        assert result[0].events == evts

    def test_events_not_shared_across_services(self) -> None:
        trends = [
            _trend("Amazon EC2"),
            _trend("Amazon RDS"),
        ]
        ec2_evts = [_event("RunInstances")]
        rds_evts = [_event("CreateDBInstance")]
        result = _run(trends, {"Amazon EC2": ec2_evts, "Amazon RDS": rds_evts})

        ec2_result = next(c for c in result if c.trend.service == "Amazon EC2")
        rds_result = next(c for c in result if c.trend.service == "Amazon RDS")
        assert ec2_result.events == ec2_evts
        assert rds_result.events == rds_evts
