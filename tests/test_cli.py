"""CLI tests — collectors are replaced by fakes, no AWS calls."""
from datetime import date, datetime, timedelta, timezone

import pytest

from aws_cost_optimizer import cli
from tests.helpers import make_service


class TestBuildServiceCosts:
    @pytest.mark.parametrize(
        ("ce_name", "key"),
        [
            ("Amazon Elastic Compute Cloud - Compute", "EC2"),
            ("Amazon Relational Database Service", "RDS"),
            ("AWS Lambda", "Lambda"),
            ("Amazon Elastic Load Balancing", "ALB"),
            ("Amazon Elastic Container Service for Kubernetes", "EKS"),
            ("Amazon Elastic Kubernetes Service", "EKS"),
            ("Amazon Simple Storage Service", "S3"),
            ("Amazon CloudFront", "CloudFront"),
        ],
    )
    def test_maps_cost_explorer_service_name(self, ce_name, key):
        costs = cli._build_service_costs([make_service(ce_name, 300.0)])
        assert costs[key] == 300.0

    def test_unknown_service_is_ignored(self):
        assert "EC2" not in cli._build_service_costs([make_service("Amazon EC2", 300.0)])


class TestUtcToday:
    def test_uses_utc_date_at_local_day_boundary(self, monkeypatch):
        # 00:30 on 1 March in UTC+2 is still 28 February in UTC, the clock
        # Cost Explorer bills by.
        local_now = datetime(2026, 3, 1, 0, 30, tzinfo=timezone(timedelta(hours=2)))

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return local_now.astimezone(tz)

        monkeypatch.setattr(cli, "datetime", FrozenDatetime)
        assert cli._utc_today() == date(2026, 2, 28)


class RecordingCostCollector:
    """Stands in for CostExplorerCollector and records the requested windows."""

    def __init__(self):
        self.windows: list[tuple[date, date]] = []

    def get_service_costs(self, start, end, granularity="MONTHLY"):
        self.windows.append((start, end))
        return []


class TestAlertWindows:
    @pytest.mark.parametrize(
        ("mode", "expected"),
        [
            ("wow", [("2026-02-22", "2026-03-01"), ("2026-02-15", "2026-02-22")]),
            ("mom", [("2026-01-30", "2026-03-01"), ("2025-12-31", "2026-01-30")]),
            ("rolling", [("2026-02-22", "2026-03-01"), ("2026-02-15", "2026-02-22"),
                         ("2026-02-08", "2026-02-15")]),
        ],
    )
    def test_windows_end_at_last_full_day(self, mode, expected):
        collector = RecordingCostCollector()
        cli._compute_alert_trends(
            mode, date(2026, 3, 1), collector, cli.SeverityThresholds(), baseline_window_weeks=2
        )
        asked = [(s.isoformat(), e.isoformat()) for s, e in collector.windows]
        assert asked == expected
