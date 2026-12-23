"""Unit tests for the LLM prompt builder — no API calls required."""

from aws_cost_optimizer.analyzers.llm import (
    _fmt_anomalies,
    _fmt_cost_overview,
    _fmt_metrics,
    _fmt_recommendations,
    build_prompt,
)
from aws_cost_optimizer.models import (
    CostTrend,
    MetricStatus,
    MetricSummary,
    Recommendation,
    Severity,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _trend(service: str, current: float, prior: float, delta: float, severity: Severity) -> CostTrend:
    return CostTrend(service=service, current_cost=current, prior_cost=prior,
                     delta_pct=delta, severity=severity)


def _fleet_metric(
    service: str,
    metric_name: str,
    avg: float,
    unit: str = "Percent",
    status: MetricStatus = MetricStatus.HEALTHY,
) -> MetricSummary:
    return MetricSummary(
        service=service, metric_name=metric_name, unit=unit,
        avg=avg, max=avg, min=avg,
        resource_id=None, status=status,
    )


def _rec(
    service: str,
    heuristic: str,
    title: str,
    savings: float,
    severity: Severity = Severity.MEDIUM,
    resource_id: str = "i-001",
    resource_name: str | None = "web-01",
) -> Recommendation:
    return Recommendation(
        resource_id=resource_id, resource_name=resource_name,
        service=service, heuristic=heuristic, title=title,
        detail="some detail", estimated_savings=savings, severity=severity,
    )


# ---------------------------------------------------------------------------
# _fmt_cost_overview
# ---------------------------------------------------------------------------

class TestFmtCostOverview:
    def test_contains_mtd(self) -> None:
        section = _fmt_cost_overview(1234.56, None, "USD", 30)
        assert "1,234.56" in section

    def test_forecast_included_when_provided(self) -> None:
        section = _fmt_cost_overview(1000.0, 1500.0, "USD", 30)
        assert "1,500.00" in section
        assert "forecast" in section.lower()

    def test_forecast_omitted_when_none(self) -> None:
        section = _fmt_cost_overview(1000.0, None, "USD", 30)
        assert "forecast" not in section.lower()

    def test_lookback_days_in_header(self) -> None:
        section = _fmt_cost_overview(0.0, None, "USD", 14)
        assert "14" in section

    def test_currency_in_header(self) -> None:
        section = _fmt_cost_overview(0.0, None, "EUR", 30)
        assert "EUR" in section


# ---------------------------------------------------------------------------
# _fmt_anomalies
# ---------------------------------------------------------------------------

class TestFmtAnomalies:
    def test_service_name_present(self) -> None:
        section = _fmt_anomalies([_trend("Amazon EC2", 500.0, 200.0, 150.0, Severity.HIGH)])
        assert "Amazon EC2" in section

    def test_severity_label_present(self) -> None:
        section = _fmt_anomalies([_trend("Lambda", 100.0, 50.0, 100.0, Severity.HIGH)])
        assert "HIGH" in section

    def test_costs_and_delta_present(self) -> None:
        section = _fmt_anomalies([_trend("S3", 300.0, 250.0, 20.0, Severity.MEDIUM)])
        assert "300.00" in section
        assert "250.00" in section
        assert "20.0%" in section

    def test_positive_delta_has_plus_sign(self) -> None:
        section = _fmt_anomalies([_trend("RDS", 200.0, 100.0, 100.0, Severity.HIGH)])
        assert "+100.0%" in section

    def test_negative_delta_no_plus_sign(self) -> None:
        section = _fmt_anomalies([_trend("CloudFront", 50.0, 100.0, -50.0, Severity.LOW)])
        assert "+-" not in section
        assert "-50.0%" in section

    def test_multiple_severities_all_included(self) -> None:
        trends = [
            _trend("EC2", 500.0, 100.0, 400.0, Severity.HIGH),
            _trend("RDS", 200.0, 150.0, 33.0, Severity.MEDIUM),
            _trend("S3", 10.0, 9.0, 11.0, Severity.LOW),
        ]
        section = _fmt_anomalies(trends)
        assert "HIGH" in section
        assert "MEDIUM" in section
        assert "LOW" in section


# ---------------------------------------------------------------------------
# _fmt_metrics
# ---------------------------------------------------------------------------

class TestFmtMetrics:
    def test_service_and_metric_name_present(self) -> None:
        m = _fleet_metric("EC2", "CPUUtilization", 85.0, status=MetricStatus.CRITICAL)
        section = _fmt_metrics([m], "7d")
        assert "EC2" in section
        assert "CPUUtilization" in section

    def test_status_label_present(self) -> None:
        m = _fleet_metric("RDS", "CPUUtilization", 70.0, status=MetricStatus.WARNING)
        section = _fmt_metrics([m], "7d")
        assert "WARNING" in section

    def test_avg_value_present(self) -> None:
        m = _fleet_metric("Lambda", "Duration", 250.0, unit="Milliseconds",
                           status=MetricStatus.HEALTHY)
        section = _fmt_metrics([m], "7d")
        assert "250.0" in section

    def test_window_in_header(self) -> None:
        section = _fmt_metrics([_fleet_metric("EC2", "CPU", 50.0)], "2w")
        assert "2w" in section

    def test_per_resource_metrics_excluded(self) -> None:
        # build_prompt passes fleet (resource_id=None) only; _fmt_metrics gets pre-filtered list
        per_res = MetricSummary(
            service="EC2", metric_name="CPUUtilization", unit="Percent",
            avg=90.0, max=95.0, min=80.0, resource_id="i-001",
        )
        # _fmt_metrics renders whatever it's given; pre-filtering is build_prompt's job
        section = _fmt_metrics([per_res], "7d")
        assert "90.0" in section  # still renders — filter happens upstream


# ---------------------------------------------------------------------------
# _fmt_recommendations
# ---------------------------------------------------------------------------

class TestFmtRecommendations:
    def test_service_and_title_present(self) -> None:
        section = _fmt_recommendations([_rec("EC2", "idle_ec2", "Idle EC2 instance", 450.0)])
        assert "EC2" in section
        assert "Idle EC2 instance" in section

    def test_savings_present(self) -> None:
        section = _fmt_recommendations([_rec("EC2", "idle_ec2", "Idle", 450.0)])
        assert "450.00" in section

    def test_zero_savings_shows_unknown(self) -> None:
        section = _fmt_recommendations([_rec("EKS", "underutilized_eks", "Underutilized", 0.0)])
        assert "unknown" in section

    def test_severity_label_present(self) -> None:
        section = _fmt_recommendations([_rec("RDS", "idle_rds", "Idle RDS", 800.0, Severity.HIGH)])
        assert "HIGH" in section

    def test_resource_name_used_over_id(self) -> None:
        section = _fmt_recommendations([_rec("EC2", "idle_ec2", "Idle", 100.0,
                                             resource_id="i-001", resource_name="web-01")])
        assert "web-01" in section

    def test_region_named_when_known(self) -> None:
        finding = _rec("EC2", "idle_ec2", "Idle", 100.0)
        finding.region = "eu-central-1"
        assert "eu-central-1" in _fmt_recommendations([finding])

    def test_resource_id_used_when_no_name(self) -> None:
        section = _fmt_recommendations([_rec("EC2", "idle_ec2", "Idle", 100.0,
                                             resource_id="i-001", resource_name=None)])
        assert "i-001" in section


# ---------------------------------------------------------------------------
# build_prompt
# ---------------------------------------------------------------------------

class TestBuildPrompt:
    def test_returns_two_strings(self) -> None:
        sys_p, user_p = build_prompt([], [], [], 0.0, None)
        assert isinstance(sys_p, str) and len(sys_p) > 0
        assert isinstance(user_p, str) and len(user_p) > 0

    def test_system_prompt_sets_role(self) -> None:
        sys_p, _ = build_prompt([], [], [], 0.0, None)
        assert "cost optimization" in sys_p.lower()

    def test_cost_overview_always_present(self) -> None:
        _, user_p = build_prompt([], [], [], 1234.56, None)
        assert "1,234.56" in user_p

    def test_anomalies_section_present_when_data_exists(self) -> None:
        anomalies = [_trend("EC2", 500.0, 100.0, 400.0, Severity.HIGH)]
        _, user_p = build_prompt(anomalies, [], [], 0.0, None)
        assert "ANOMALIES" in user_p
        assert "EC2" in user_p

    def test_anomalies_section_absent_when_empty(self) -> None:
        _, user_p = build_prompt([], [], [], 0.0, None)
        assert "ANOMALIES" not in user_p

    def test_metrics_section_present_when_fleet_data_exists(self) -> None:
        fleet = [_fleet_metric("EC2", "CPUUtilization", 85.0, status=MetricStatus.CRITICAL)]
        _, user_p = build_prompt([], [fleet[0]], [], 0.0, None)
        assert "CLOUDWATCH" in user_p

    def test_metrics_section_absent_for_per_resource_only(self) -> None:
        # Per-resource metrics (resource_id set) should not appear — only fleet aggregates do
        per_res = MetricSummary(
            service="EC2", metric_name="CPUUtilization", unit="Percent",
            avg=90.0, max=95.0, min=80.0, resource_id="i-001",
        )
        _, user_p = build_prompt([], [per_res], [], 0.0, None)
        assert "CLOUDWATCH" not in user_p

    def test_recommendations_section_present_when_data_exists(self) -> None:
        recs = [_rec("EC2", "idle_ec2", "Idle EC2 instance", 450.0)]
        _, user_p = build_prompt([], [], recs, 0.0, None)
        assert "RECOMMENDATIONS" in user_p
        assert "Idle EC2 instance" in user_p

    def test_recommendations_section_absent_when_empty(self) -> None:
        _, user_p = build_prompt([], [], [], 0.0, None)
        assert "RECOMMENDATIONS" not in user_p

    def test_failed_sources_are_named_in_the_prompt(self) -> None:
        gap = "CloudWatch metrics for rds unavailable (AccessDeniedException)"
        _, user_p = build_prompt([], [], [], 0.0, None, data_gaps=[gap])
        assert "DATA GAPS" in user_p
        assert gap in user_p

    def test_data_gaps_section_absent_when_all_sources_answered(self) -> None:
        _, user_p = build_prompt([], [], [], 0.0, None)
        assert "DATA GAPS" not in user_p

    def test_forecast_in_prompt_when_provided(self) -> None:
        _, user_p = build_prompt([], [], [], 1000.0, 1500.0)
        assert "1,500.00" in user_p

    def test_window_passed_to_metrics_section(self) -> None:
        fleet = [_fleet_metric("EC2", "CPUUtilization", 50.0)]
        _, user_p = build_prompt([], [fleet[0]], [], 0.0, None, window="2w")
        assert "2w" in user_p

    def test_lookback_days_passed_to_overview(self) -> None:
        _, user_p = build_prompt([], [], [], 0.0, None, lookback_days=14)
        assert "14" in user_p

    def test_all_sections_present_with_full_data(self) -> None:
        anomalies = [_trend("EC2", 500.0, 100.0, 400.0, Severity.HIGH)]
        fleet = [_fleet_metric("RDS", "CPUUtilization", 85.0, status=MetricStatus.CRITICAL)]
        recs = [_rec("EC2", "idle_ec2", "Idle EC2", 450.0)]
        _, user_p = build_prompt(anomalies, [fleet[0]], recs, 1500.0, 2000.0)
        assert "SPEND OVERVIEW" in user_p
        assert "ANOMALIES" in user_p
        assert "CLOUDWATCH" in user_p
        assert "RECOMMENDATIONS" in user_p
