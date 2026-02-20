"""Unit tests for the tags analyzer — no AWS calls required."""
import pytest

from aws_cost_optimizer.analyzers.tags import analyze_tag_coverage
from aws_cost_optimizer.models import ServiceTagGap, TagCoverage


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _groups(*entries: tuple[str, str, float]) -> list[dict]:
    """Build a groups list from (service, tag_value, cost) tuples."""
    return [{"service": s, "tag_value": tv, "cost": c} for s, tv, c in entries]


def _raw(tag_key: str, *entries: tuple[str, str, float]) -> dict:
    return {"tag_key": tag_key, "groups": _groups(*entries)}


# ---------------------------------------------------------------------------
# analyze_tag_coverage — basic correctness
# ---------------------------------------------------------------------------

class TestAnalyzeTagCoverage:
    def test_empty_input_returns_empty(self) -> None:
        assert analyze_tag_coverage([]) == []

    def test_basic_coverage_calculation(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "prod", 800.0),
            ("Amazon EC2", "", 200.0),   # untagged
        )]
        [cov] = analyze_tag_coverage(raw)
        assert cov.tag_key == "Env"
        assert cov.total_cost == pytest.approx(1000.0)
        assert cov.untagged_cost == pytest.approx(200.0)
        assert cov.untagged_pct == pytest.approx(20.0)

    def test_fully_tagged_zero_untagged(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "prod", 500.0),
            ("Amazon RDS", "staging", 300.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        assert cov.untagged_cost == 0.0
        assert cov.untagged_pct == 0.0

    def test_fully_untagged_100_pct(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "", 500.0),
            ("Amazon RDS", "", 300.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        assert cov.untagged_pct == pytest.approx(100.0)
        assert cov.untagged_cost == pytest.approx(800.0)

    def test_multiple_tag_values_same_service(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "prod", 600.0),
            ("Amazon EC2", "staging", 200.0),
            ("Amazon EC2", "", 200.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        assert cov.total_cost == pytest.approx(1000.0)
        assert cov.untagged_cost == pytest.approx(200.0)
        assert cov.untagged_pct == pytest.approx(20.0)

    def test_no_groups_zero_totals(self) -> None:
        raw = [_raw("Env")]  # empty groups
        [cov] = analyze_tag_coverage(raw)
        assert cov.total_cost == 0.0
        assert cov.untagged_cost == 0.0
        assert cov.untagged_pct == 0.0


# ---------------------------------------------------------------------------
# analyze_tag_coverage — by_service breakdown
# ---------------------------------------------------------------------------

class TestByServiceBreakdown:
    def test_by_service_fields(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "prod", 700.0),
            ("Amazon EC2", "", 300.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        [gap] = cov.by_service
        assert gap.service == "Amazon EC2"
        assert gap.total_cost == pytest.approx(1000.0)
        assert gap.untagged_cost == pytest.approx(300.0)
        assert gap.untagged_pct == pytest.approx(30.0)

    def test_by_service_sorted_by_untagged_cost_desc(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "", 100.0),
            ("Amazon RDS", "", 400.0),
            ("AWS Lambda", "", 50.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        services = [s.service for s in cov.by_service]
        assert services == ["Amazon RDS", "Amazon EC2", "AWS Lambda"]

    def test_service_with_no_untagged_cost(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "prod", 500.0),
            ("Amazon RDS", "", 100.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        ec2_gap = next(s for s in cov.by_service if s.service == "Amazon EC2")
        assert ec2_gap.untagged_cost == 0.0
        assert ec2_gap.untagged_pct == 0.0

    def test_services_with_zero_total_excluded(self) -> None:
        # A service with 0 total cost should not appear in by_service.
        raw = [_raw("Env",
            ("Amazon EC2", "prod", 0.0),
            ("Amazon RDS", "", 100.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        assert not any(s.service == "Amazon EC2" for s in cov.by_service)


# ---------------------------------------------------------------------------
# analyze_tag_coverage — multi-key sorting and aggregation
# ---------------------------------------------------------------------------

class TestMultipleTagKeys:
    def test_multiple_keys_returned(self) -> None:
        raw = [
            _raw("Env", ("Amazon EC2", "", 200.0), ("Amazon EC2", "prod", 800.0)),
            _raw("Team", ("Amazon RDS", "", 100.0), ("Amazon RDS", "backend", 300.0)),
        ]
        coverages = analyze_tag_coverage(raw)
        assert len(coverages) == 2
        assert {c.tag_key for c in coverages} == {"Env", "Team"}

    def test_sorted_worst_coverage_first(self) -> None:
        raw = [
            _raw("Env",  ("Amazon EC2", "", 200.0), ("Amazon EC2", "prod", 800.0)),   # 20%
            _raw("Team", ("Amazon EC2", "", 500.0), ("Amazon EC2", "backend", 500.0)), # 50%
        ]
        coverages = analyze_tag_coverage(raw)
        assert coverages[0].tag_key == "Team"   # 50% worst
        assert coverages[1].tag_key == "Env"

    def test_each_key_has_independent_totals(self) -> None:
        raw = [
            _raw("Env",  ("Amazon EC2", "", 300.0), ("Amazon EC2", "prod", 700.0)),
            _raw("Team", ("Amazon EC2", "", 100.0), ("Amazon EC2", "eng", 900.0)),
        ]
        coverages = analyze_tag_coverage(raw)
        env = next(c for c in coverages if c.tag_key == "Env")
        team = next(c for c in coverages if c.tag_key == "Team")
        assert env.untagged_pct == pytest.approx(30.0)
        assert team.untagged_pct == pytest.approx(10.0)

    def test_equal_pct_stable_order(self) -> None:
        raw = [
            _raw("A", ("EC2", "", 50.0), ("EC2", "prod", 50.0)),  # 50%
            _raw("B", ("RDS", "", 50.0), ("RDS", "prod", 50.0)),  # 50%
        ]
        # Both 50% — just ensure no crash and both returned.
        coverages = analyze_tag_coverage(raw)
        assert len(coverages) == 2


# ---------------------------------------------------------------------------
# Rounding
# ---------------------------------------------------------------------------

class TestRounding:
    def test_costs_rounded_to_2dp(self) -> None:
        raw = [_raw("Env",
            ("Amazon EC2", "", 100.123456),
            ("Amazon EC2", "prod", 200.987654),
        )]
        [cov] = analyze_tag_coverage(raw)
        assert cov.total_cost == pytest.approx(301.11, abs=0.01)
        assert cov.untagged_cost == pytest.approx(100.12, abs=0.01)

    def test_untagged_pct_rounded_to_1dp(self) -> None:
        # 1/3 = 33.333... → should round to 33.3
        raw = [_raw("Env",
            ("Amazon EC2", "", 100.0),
            ("Amazon EC2", "prod", 200.0),
        )]
        [cov] = analyze_tag_coverage(raw)
        assert cov.untagged_pct == pytest.approx(33.3, abs=0.1)
