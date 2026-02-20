"""Unit tests for cost_trends analyzer — no AWS calls required."""
from datetime import date

import pytest

from aws_cost_optimizer.analyzers.cost_trends import (
    _classify_severity,
    compute_mtd,
    compute_period_delta,
    forecast_month_end,
    top_movers,
)
from aws_cost_optimizer.models import CostTrend, DailyCost, ServiceCost, Severity, SeverityThresholds


# ---------------------------------------------------------------------------
# Helpers / fixtures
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


def fake_date(today: date) -> type:
    """Return a drop-in replacement for the `date` class with a fixed today()."""
    return type("FakeDate", (), {
        "today": staticmethod(lambda: today),
        "fromisoformat": staticmethod(date.fromisoformat),
        "replace": date.replace,
    })


@pytest.fixture
def freeze_date(monkeypatch):
    """Fixture: freeze_date(date(2026, 2, 10)) pins date.today() in cost_trends."""
    def _freeze(d: date) -> None:
        monkeypatch.setattr("aws_cost_optimizer.analyzers.cost_trends.date", fake_date(d))
    return _freeze


# ---------------------------------------------------------------------------
# _classify_severity
# ---------------------------------------------------------------------------

class TestClassifySeverity:
    def setup_method(self):
        self.t = SeverityThresholds(
            medium_pct=20.0, high_pct=50.0,
            medium_dollars=500.0, high_dollars=2000.0,
        )

    def test_negative_delta_is_low(self):
        assert _classify_severity(-30.0, -100.0, self.t) == Severity.LOW

    def test_zero_delta_is_low(self):
        assert _classify_severity(0.0, 0.0, self.t) == Severity.LOW

    def test_pct_triggers_medium(self):
        # 25% pct, $10 abs — pct alone exceeds medium_pct
        assert _classify_severity(25.0, 10.0, self.t) == Severity.MEDIUM

    def test_dollars_triggers_medium(self):
        # 5% pct, $600 abs — dollars alone exceed medium_dollars
        assert _classify_severity(5.0, 600.0, self.t) == Severity.MEDIUM

    def test_pct_triggers_high(self):
        # 55% pct, $100 abs — pct alone exceeds high_pct
        assert _classify_severity(55.0, 100.0, self.t) == Severity.HIGH

    def test_dollars_triggers_high(self):
        # 10% pct, $2500 abs — dollars alone exceed high_dollars
        assert _classify_severity(10.0, 2500.0, self.t) == Severity.HIGH

    def test_below_all_thresholds_is_low(self):
        # 15% pct, $200 abs — below medium on both axes
        assert _classify_severity(15.0, 200.0, self.t) == Severity.LOW

    def test_exactly_at_medium_pct_boundary(self):
        assert _classify_severity(20.0, 10.0, self.t) == Severity.MEDIUM

    def test_just_below_medium_pct_boundary(self):
        assert _classify_severity(19.99, 10.0, self.t) == Severity.LOW


# ---------------------------------------------------------------------------
# compute_mtd
# ---------------------------------------------------------------------------

class TestComputeMtd:
    def test_sums_only_current_month(self, freeze_date):
        freeze_date(date(2026, 2, 10))
        costs = [
            make_daily("2026-01-31", 999.0),  # prior month — excluded
            make_daily("2026-02-01", 100.0),
            make_daily("2026-02-05", 200.0),
            make_daily("2026-02-10", 50.0),
        ]
        assert compute_mtd(costs) == pytest.approx(350.0)

    def test_empty_list_returns_zero(self, freeze_date):
        freeze_date(date(2026, 2, 10))
        assert compute_mtd([]) == pytest.approx(0.0)

    def test_all_prior_month_returns_zero(self, freeze_date):
        freeze_date(date(2026, 2, 10))
        costs = [make_daily("2026-01-15", 500.0), make_daily("2026-01-31", 200.0)]
        assert compute_mtd(costs) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# compute_period_delta
# ---------------------------------------------------------------------------

class TestComputePeriodDelta:
    def test_basic_increase_is_medium(self):
        # EC2: $375 → $450 (+20%, +$75). 20% >= medium_pct → MEDIUM via pct.
        current = [make_service("EC2", 450.0)]
        prior = [make_service("EC2", 375.0)]
        trends = compute_period_delta(current, prior)

        assert len(trends) == 1
        t = trends[0]
        assert t.service == "EC2"
        assert t.current_cost == pytest.approx(450.0)
        assert t.prior_cost == pytest.approx(375.0)
        assert t.delta_pct == pytest.approx(20.0)
        assert t.severity == Severity.MEDIUM

    def test_large_increase_is_high(self):
        # EC2: $1000 → $1600 (+60%, +$600). 60% >= high_pct AND $600 >= medium_dollars.
        current = [make_service("EC2", 1600.0)]
        prior = [make_service("EC2", 1000.0)]
        trends = compute_period_delta(current, prior)
        assert trends[0].severity == Severity.HIGH

    def test_new_service_is_high(self):
        # CloudFront $0 → $55: delta_pct=100 >= high_pct(50) → HIGH via pct.
        # New services always hit HIGH because delta_pct is set to 100%.
        current = [make_service("CloudFront", 55.0)]
        prior = []
        trends = compute_period_delta(current, prior)

        assert len(trends) == 1
        assert trends[0].prior_cost == pytest.approx(0.0)
        assert trends[0].delta_pct == pytest.approx(100.0)
        assert trends[0].severity == Severity.HIGH

    def test_no_change_is_low(self):
        current = [make_service("RDS", 320.0)]
        prior = [make_service("RDS", 320.0)]
        trends = compute_period_delta(current, prior)
        assert trends[0].severity == Severity.LOW

    def test_decrease_is_low(self):
        current = [make_service("Lambda", 5.0)]
        prior = [make_service("Lambda", 10.0)]
        trends = compute_period_delta(current, prior)
        assert trends[0].delta_pct == pytest.approx(-50.0)
        assert trends[0].severity == Severity.LOW

    def test_service_only_in_prior_omitted(self):
        trends = compute_period_delta([], [make_service("EC2", 375.0)])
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
        trends = compute_period_delta(current, prior)
        by_service = {t.service: t for t in trends}
        assert set(by_service.keys()) == {"EC2", "S3", "Lambda"}
        assert by_service["Lambda"].prior_cost == pytest.approx(0.0)
        assert by_service["Lambda"].severity == Severity.HIGH  # 100% pct growth >= high_pct

    def test_custom_thresholds(self):
        # With very high thresholds, even a big increase stays LOW.
        thresholds = SeverityThresholds(medium_pct=200.0, high_pct=500.0,
                                        medium_dollars=10_000.0, high_dollars=50_000.0)
        current = [make_service("EC2", 450.0)]
        prior = [make_service("EC2", 375.0)]
        trends = compute_period_delta(current, prior, thresholds)
        assert trends[0].severity == Severity.LOW

    def test_negligible_prior_cost_treated_as_new_service(self):
        current = [make_service("EC2", 100.0)]
        prior = [make_service("EC2", 0.0)]
        trends = compute_period_delta(current, prior)
        assert trends[0].delta_pct == pytest.approx(100.0)
        assert trends[0].severity == Severity.HIGH  # 100% pct >= high_pct


# ---------------------------------------------------------------------------
# top_movers
# ---------------------------------------------------------------------------

class TestTopMovers:
    def _make_trend(self, service: str, cost: float, delta: float) -> CostTrend:
        sev = Severity.HIGH if delta >= 50 else Severity.MEDIUM if delta >= 20 else Severity.LOW
        return CostTrend(
            service=service,
            current_cost=cost,
            prior_cost=0.0,
            delta_pct=delta,
            severity=sev,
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
    def test_linear_extrapolation(self, freeze_date):
        freeze_date(date(2026, 2, 10))
        costs = [make_daily(f"2026-02-{d:02d}", 100.0) for d in range(1, 11)]
        result = forecast_month_end(costs)
        assert result == pytest.approx(2800.0)

    def test_returns_none_with_fewer_than_2_points(self, freeze_date):
        freeze_date(date(2026, 2, 5))
        assert forecast_month_end([make_daily("2026-02-05", 100.0)]) is None

    def test_returns_none_with_empty_list(self, freeze_date):
        freeze_date(date(2026, 2, 5))
        assert forecast_month_end([]) is None

    def test_ignores_prior_month_data(self, freeze_date):
        freeze_date(date(2026, 2, 5))
        costs = [
            make_daily("2026-01-31", 9999.0),
            make_daily("2026-02-01", 50.0),
            make_daily("2026-02-02", 50.0),
            make_daily("2026-02-03", 50.0),
            make_daily("2026-02-04", 50.0),
            make_daily("2026-02-05", 50.0),
        ]
        assert forecast_month_end(costs) == pytest.approx(1400.0)

    def test_exactly_two_points_does_not_return_none(self, freeze_date):
        freeze_date(date(2026, 2, 2))
        costs = [make_daily("2026-02-01", 100.0), make_daily("2026-02-02", 100.0)]
        result = forecast_month_end(costs)
        assert result is not None
        assert result == pytest.approx(100.0 * 28)
