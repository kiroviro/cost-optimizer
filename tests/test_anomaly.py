"""Unit tests for rolling baseline anomaly detection."""
from datetime import date

import pytest

from aws_cost_optimizer.analyzers.anomaly import compute_rolling_baseline
from aws_cost_optimizer.models import ServiceCost, Severity, SeverityThresholds


def make_service(service: str, cost: float, start: str = "2026-02-01", end: str = "2026-02-08") -> ServiceCost:
    return ServiceCost(
        service=service,
        period_start=date.fromisoformat(start),
        period_end=date.fromisoformat(end),
        cost=cost,
        currency="USD",
    )


# Default thresholds used across most tests
THRESHOLDS = SeverityThresholds(
    medium_pct=20.0, high_pct=50.0,
    medium_dollars=500.0, high_dollars=2000.0,
)


class TestComputeRollingBaseline:
    def test_single_prior_week_behaves_like_period_delta(self):
        # With one prior week, rolling baseline == WoW comparison.
        current = [make_service("EC2", 600.0, "2026-02-08", "2026-02-15")]
        prior = [[make_service("EC2", 500.0, "2026-02-01", "2026-02-08")]]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)

        assert len(trends) == 1
        t = trends[0]
        assert t.service == "EC2"
        assert t.prior_cost == pytest.approx(500.0)
        assert t.delta_pct == pytest.approx(20.0)
        assert t.severity == Severity.MEDIUM

    def test_averages_across_prior_weeks(self):
        # Baseline average = (200 + 400) / 2 = 300
        current = [make_service("EC2", 600.0, "2026-02-15", "2026-02-22")]
        prior = [
            [make_service("EC2", 200.0, "2026-02-08", "2026-02-15")],
            [make_service("EC2", 400.0, "2026-02-01", "2026-02-08")],
        ]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)

        assert len(trends) == 1
        t = trends[0]
        assert t.prior_cost == pytest.approx(300.0)
        assert t.delta_pct == pytest.approx(100.0)  # (600-300)/300 * 100
        assert t.severity == Severity.HIGH

    def test_service_absent_from_some_prior_weeks_uses_partial_average(self):
        # S3 only appears in week 1 (not week 2), so average = 100/2 = 50
        current = [make_service("S3", 120.0, "2026-02-15", "2026-02-22")]
        prior = [
            [make_service("S3", 100.0, "2026-02-08", "2026-02-15")],
            [],  # S3 absent in week 2 — contributes 0 to average
        ]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)

        assert len(trends) == 1
        t = trends[0]
        assert t.prior_cost == pytest.approx(50.0)  # (100 + 0) / 2

    def test_new_service_in_current_not_in_any_prior_week(self):
        # Lambda never appeared in baseline → prior_cost=0, delta_pct=100
        current = [make_service("Lambda", 50.0, "2026-02-15", "2026-02-22")]
        prior = [
            [make_service("EC2", 500.0, "2026-02-08", "2026-02-15")],
            [make_service("EC2", 500.0, "2026-02-01", "2026-02-08")],
        ]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)
        by_service = {t.service: t for t in trends}

        assert "Lambda" in by_service
        assert by_service["Lambda"].prior_cost == pytest.approx(0.0)
        assert by_service["Lambda"].delta_pct == pytest.approx(100.0)

    def test_empty_prior_weeks_treats_all_as_new(self):
        current = [make_service("EC2", 500.0)]
        trends = compute_rolling_baseline(current, [], THRESHOLDS)

        assert len(trends) == 1
        assert trends[0].prior_cost == pytest.approx(0.0)

    def test_decrease_from_baseline_is_low(self):
        current = [make_service("EC2", 300.0, "2026-02-15", "2026-02-22")]
        prior = [
            [make_service("EC2", 500.0, "2026-02-08", "2026-02-15")],
            [make_service("EC2", 500.0, "2026-02-01", "2026-02-08")],
        ]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)
        assert trends[0].severity == Severity.LOW
        assert trends[0].delta_pct < 0

    def test_multiple_services_all_processed(self):
        current = [
            make_service("EC2", 600.0, "2026-02-15", "2026-02-22"),
            make_service("S3", 100.0, "2026-02-15", "2026-02-22"),
        ]
        prior = [
            [
                make_service("EC2", 500.0, "2026-02-08", "2026-02-15"),
                make_service("S3", 95.0, "2026-02-08", "2026-02-15"),
            ]
        ]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)
        by_service = {t.service: t for t in trends}

        assert set(by_service.keys()) == {"EC2", "S3"}
        assert by_service["EC2"].prior_cost == pytest.approx(500.0)
        assert by_service["S3"].prior_cost == pytest.approx(95.0)

    def test_aggregates_multiple_daily_records_in_current_week(self):
        # Multiple ServiceCost entries for same service (DAILY granularity returns one per day)
        current = [
            make_service("EC2", 100.0, "2026-02-15", "2026-02-16"),
            make_service("EC2", 100.0, "2026-02-16", "2026-02-17"),
            make_service("EC2", 100.0, "2026-02-17", "2026-02-18"),
        ]
        prior = [[make_service("EC2", 250.0, "2026-02-08", "2026-02-15")]]
        trends = compute_rolling_baseline(current, prior, THRESHOLDS)

        assert len(trends) == 1
        assert trends[0].current_cost == pytest.approx(300.0)
        assert trends[0].prior_cost == pytest.approx(250.0)
