"""Unit tests for the metrics analyzer — no AWS calls required."""
import pytest

from aws_cost_optimizer.analyzers.metrics import classify_metrics
from aws_cost_optimizer.models import MetricStatus, MetricSummary, MetricThresholds


def make_metric(
    metric_name: str = "CPUUtilization",
    unit: str = "Percent",
    avg: float = 50.0,
    max: float = 80.0,
    min: float = 20.0,
    service: str = "EC2",
    resource_id: str | None = "i-001",
) -> MetricSummary:
    return MetricSummary(
        service=service,
        metric_name=metric_name,
        unit=unit,
        avg=avg,
        max=max,
        min=min,
        resource_id=resource_id,
    )


DEFAULT = MetricThresholds(warning_pct=60.0, critical_pct=80.0,
                           warning_error_rate=1.0, critical_error_rate=5.0)


class TestClassifyMetrics:
    def test_returns_same_list(self) -> None:
        summaries = [make_metric()]
        result = classify_metrics(summaries, DEFAULT)
        assert result is summaries

    def test_healthy_below_warning(self) -> None:
        s = make_metric(avg=40.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.HEALTHY

    def test_warning_at_warning_pct(self) -> None:
        s = make_metric(avg=60.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.WARNING

    def test_warning_just_above_warning_pct(self) -> None:
        s = make_metric(avg=60.1)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.WARNING

    def test_critical_at_critical_pct(self) -> None:
        s = make_metric(avg=80.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.CRITICAL

    def test_critical_above_critical_pct(self) -> None:
        s = make_metric(avg=95.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.CRITICAL

    def test_just_below_warning_is_healthy(self) -> None:
        s = make_metric(avg=59.99)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.HEALTHY

    # ── Count / Bytes / non-percent metrics — always HEALTHY ──────────────

    def test_count_metric_always_healthy(self) -> None:
        s = make_metric(metric_name="Invocations", unit="Count", avg=1_000_000.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.HEALTHY

    def test_bytes_metric_always_healthy(self) -> None:
        s = make_metric(metric_name="NetworkIn", unit="Bytes", avg=5e9)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.HEALTHY

    def test_milliseconds_metric_always_healthy(self) -> None:
        s = make_metric(metric_name="Duration", unit="Milliseconds", avg=3000.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.HEALTHY

    # ── Error rate metrics ────────────────────────────────────────────────

    def test_error_rate_healthy(self) -> None:
        s = make_metric(metric_name="TotalErrorRate", unit="Percent", avg=0.5)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.HEALTHY

    def test_error_rate_warning(self) -> None:
        s = make_metric(metric_name="TotalErrorRate", unit="Percent", avg=1.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.WARNING

    def test_error_rate_critical(self) -> None:
        s = make_metric(metric_name="TotalErrorRate", unit="Percent", avg=5.0)
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.CRITICAL

    # ── Named percent metrics (EKS, EBS) ──────────────────────────────────

    def test_node_cpu_utilization_classified(self) -> None:
        s = make_metric(metric_name="node_cpu_utilization", unit="Percent", avg=85.0, service="EKS")
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.CRITICAL

    def test_volume_throughput_classified(self) -> None:
        s = make_metric(metric_name="VolumeThroughputPercentage", unit="Percent", avg=65.0, service="EBS")
        classify_metrics([s], DEFAULT)
        assert s.status == MetricStatus.WARNING

    # ── Custom thresholds ─────────────────────────────────────────────────

    def test_custom_thresholds_change_classification(self) -> None:
        strict = MetricThresholds(warning_pct=30.0, critical_pct=50.0,
                                  warning_error_rate=0.5, critical_error_rate=2.0)
        s = make_metric(avg=40.0)
        classify_metrics([s], strict)
        assert s.status == MetricStatus.WARNING

    def test_relaxed_thresholds_keeps_healthy(self) -> None:
        relaxed = MetricThresholds(warning_pct=90.0, critical_pct=99.0,
                                   warning_error_rate=10.0, critical_error_rate=20.0)
        s = make_metric(avg=85.0)
        classify_metrics([s], relaxed)
        assert s.status == MetricStatus.HEALTHY

    # ── Fleet aggregates are classified too ───────────────────────────────

    def test_fleet_aggregate_classified(self) -> None:
        fleet = make_metric(avg=82.0, resource_id=None)
        classify_metrics([fleet], DEFAULT)
        assert fleet.status == MetricStatus.CRITICAL

    # ── Default thresholds used when None passed ──────────────────────────

    def test_none_thresholds_uses_defaults(self) -> None:
        s = make_metric(avg=85.0)
        classify_metrics([s], None)
        assert s.status == MetricStatus.CRITICAL

    # ── Multiple summaries classified in one call ─────────────────────────

    def test_multiple_summaries(self) -> None:
        summaries = [
            make_metric(avg=40.0, resource_id="i-001"),
            make_metric(avg=65.0, resource_id="i-002"),
            make_metric(avg=90.0, resource_id="i-003"),
        ]
        classify_metrics(summaries, DEFAULT)
        assert summaries[0].status == MetricStatus.HEALTHY
        assert summaries[1].status == MetricStatus.WARNING
        assert summaries[2].status == MetricStatus.CRITICAL
