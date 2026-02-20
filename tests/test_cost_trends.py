"""Unit tests for cost_trends analyzer — no AWS calls required."""
from datetime import date

import pytest

from aws_cost_optimizer.analyzers.cost_trends import (
    compute_mtd,
    compute_period_delta,
    forecast_month_end,
    top_movers,
)
from aws_cost_optimizer.models import CostTrend, DailyCost, ServiceCost


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_daily(d: str, cost: float) -> DailyCost:
    return DailyCost(date=date.fromisoformat(d), total_cost=cost, currency="USD")


def make_service(service: str, cost: float, start: str = "2026-02-01", end: str = "2026-02-08") -> ServiceCost:
    return ServiceCost(
        service=service,
        period_start=date.fromisoformat(start),
        period_end=date.fromisoformat(end),
        cost=cost,
        currency="USD",
    )


# ---------------------------------------------------------------------------
# compute_mtd
# ---------------------------------------------------------------------------

class TestComputeMtd:
    def test_sums_only_current_month(self, monkeypatch):
        monkeypatch.setattr(
            "aws_cost_optimizer.analyzers.cost_trends.date",
            type("FakeDate", (), {
                "today": staticmethod(lambda: date(2026, 2, 10)),
                "fromisoformat": staticmethod(date.fromisoformat),
            }),
        )
        costs = [
            make_daily("2026-01-31", 999.0),  # prior month — excluded
            make_daily("2026-02-01", 100.0),
            make_daily("2026-02-05", 200.0),
            make_daily("2026-02-10", 50.0),
        ]
        assert compute_mtd(costs) == pytest.approx(350.0)

    def test_empty_list_returns_zero(self, monkeypatch):
        monkeypatch.setattr(
            "aws_cost_optimizer.analyzers.cost_trends.date",
            type("FakeDate", (), {
                "today": staticmethod(lambda: date(2026, 2, 10)),
                "fromisoformat": staticmethod(date.fromisoformat),
            }),
        )
        assert compute_mtd([]) == pytest.approx(0.0)

    def test_all_prior_month_returns_zero(self, monkeypatch):
        monkeypatch.setattr(
            "aws_cost_optimizer.analyzers.cost_trends.date",
            type("FakeDate", (), {
                "today": staticmethod(lambda: date(2026, 2, 10)),
                "fromisoformat": staticmethod(date.fromisoformat),
            }),
        )
        costs = [make_daily("2026-01-15", 500.0), make_daily("2026-01-31", 200.0)]
        assert compute_mtd(costs) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# compute_period_delta
# ---------------------------------------------------------------------------

class TestComputePeriodDelta:
    def test_basic_increase_flags_spike(self):
        current = [make_service("EC2", 450.0)]
        prior = [make_service("EC2", 375.0)]
        trends = compute_period_delta(current, prior, anomaly_threshold_pct=20.0)

        assert len(trends) == 1
        t = trends[0]
        assert t.service == "EC2"
        assert t.current_cost == pytest.approx(450.0)
        assert t.prior_cost == pytest.approx(375.0)
        assert t.delta_pct == pytest.approx(20.0)
        assert t.is_spike is True

    def test_new_service_treated_as_100_pct_growth(self):
        current = [make_service("CloudFront", 55.0)]
        prior = []
        trends = compute_period_delta(current, prior, anomaly_threshold_pct=20.0)

        assert len(trends) == 1
        t = trends[0]
        assert t.prior_cost == pytest.approx(0.0)
        assert t.delta_pct == pytest.approx(100.0)
        assert t.is_spike is True

    def test_no_change_not_spike(self):
        current = [make_service("RDS", 320.0)]
        prior = [make_service("RDS", 320.0)]
        trends = compute_period_delta(current, prior, anomaly_threshold_pct=20.0)

        assert trends[0].delta_pct == pytest.approx(0.0)
        assert trends[0].is_spike is False

    def test_decrease_not_spike(self):
        current = [make_service("Lambda", 5.0)]
        prior = [make_service("Lambda", 10.0)]
        trends = compute_period_delta(current, prior, anomaly_threshold_pct=20.0)

        assert trends[0].delta_pct == pytest.approx(-50.0)
        assert trends[0].is_spike is False

    def test_service_only_in_prior_omitted(self):
        current = []
        prior = [make_service("EC2", 375.0)]
        trends = compute_period_delta(current, prior)
        assert trends == []

    def test_multiple_services(self):
        current = [
            make_service("EC2", 450.0),
            make_service("S3", 85.5),
            make_service("Lambda", 12.3),
        ]
        prior = [
            make_service("EC2", 375.0),
            make_service("S3", 82.0),
        ]
        trends = compute_period_delta(current, prior, anomaly_threshold_pct=20.0)
        by_service = {t.service: t for t in trends}

        assert set(by_service.keys()) == {"EC2", "S3", "Lambda"}
        assert by_service["Lambda"].prior_cost == pytest.approx(0.0)
        assert by_service["Lambda"].is_spike is True

    def test_threshold_boundary_below_not_spike(self):
        # 19.9% growth — just under the 20% threshold
        current = [make_service("EC2", 374.625)]
        prior = [make_service("EC2", 312.96)]  # ~19.7% growth
        trends = compute_period_delta(current, prior, anomaly_threshold_pct=20.0)
        assert trends[0].is_spike is False


# ---------------------------------------------------------------------------
# top_movers
# ---------------------------------------------------------------------------

class TestTopMovers:
    def _make_trend(self, service: str, cost: float, delta: float) -> CostTrend:
        return CostTrend(
            service=service,
            current_cost=cost,
            prior_cost=0.0,
            delta_pct=delta,
            is_spike=delta >= 20.0,
        )

    def test_returns_top_n_by_spend(self):
        trends = [
            self._make_trend("A", 100.0, 5.0),
            self._make_trend("B", 500.0, 1.0),
            self._make_trend("C", 300.0, 2.0),
            self._make_trend("D", 50.0, 50.0),
        ]
        by_spend, _ = top_movers(trends, n=2)
        assert [t.service for t in by_spend] == ["B", "C"]

    def test_returns_top_n_by_growth(self):
        trends = [
            self._make_trend("A", 100.0, 5.0),
            self._make_trend("B", 500.0, 1.0),
            self._make_trend("C", 300.0, 2.0),
            self._make_trend("D", 50.0, 50.0),
        ]
        _, by_growth = top_movers(trends, n=2)
        assert [t.service for t in by_growth] == ["D", "A"]

    def test_n_larger_than_list_returns_all(self):
        trends = [self._make_trend("X", 10.0, 10.0)]
        by_spend, by_growth = top_movers(trends, n=10)
        assert len(by_spend) == 1
        assert len(by_growth) == 1

    def test_empty_list(self):
        by_spend, by_growth = top_movers([], n=5)
        assert by_spend == []
        assert by_growth == []


# ---------------------------------------------------------------------------
# forecast_month_end
# ---------------------------------------------------------------------------

class TestForecastMonthEnd:
    def test_linear_extrapolation(self, monkeypatch):
        # Simulate: 10 days into a 28-day month, $100/day avg → forecast $2800
        monkeypatch.setattr(
            "aws_cost_optimizer.analyzers.cost_trends.date",
            type("FakeDate", (), {
                "today": staticmethod(lambda: date(2026, 2, 10)),
                "fromisoformat": staticmethod(date.fromisoformat),
            }),
        )
        costs = [make_daily(f"2026-02-{d:02d}", 100.0) for d in range(1, 11)]
        result = forecast_month_end(costs)
        # 10 days elapsed, $1000 total → avg $100/day × 28 days = $2800
        assert result == pytest.approx(2800.0)

    def test_returns_none_with_fewer_than_2_points(self, monkeypatch):
        monkeypatch.setattr(
            "aws_cost_optimizer.analyzers.cost_trends.date",
            type("FakeDate", (), {
                "today": staticmethod(lambda: date(2026, 2, 5)),
                "fromisoformat": staticmethod(date.fromisoformat),
            }),
        )
        costs = [make_daily("2026-02-05", 100.0)]
        assert forecast_month_end(costs) is None

    def test_ignores_prior_month_data(self, monkeypatch):
        monkeypatch.setattr(
            "aws_cost_optimizer.analyzers.cost_trends.date",
            type("FakeDate", (), {
                "today": staticmethod(lambda: date(2026, 2, 5)),
                "fromisoformat": staticmethod(date.fromisoformat),
            }),
        )
        costs = [
            make_daily("2026-01-31", 9999.0),  # should be excluded
            make_daily("2026-02-01", 50.0),
            make_daily("2026-02-02", 50.0),
            make_daily("2026-02-03", 50.0),
            make_daily("2026-02-04", 50.0),
            make_daily("2026-02-05", 50.0),
        ]
        result = forecast_month_end(costs)
        # 5 days elapsed, $250 total → avg $50/day × 28 = $1400
        assert result == pytest.approx(1400.0)
