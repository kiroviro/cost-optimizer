"""Metric utilization classifier.

Classifies MetricSummary objects as HEALTHY, WARNING, or CRITICAL based on
configurable thresholds. Percentage-based metrics (CPU, memory, error rates)
are evaluated against warning_pct / critical_pct thresholds. Count and byte
metrics are informational and always return HEALTHY.
"""
from aws_cost_optimizer.models import MetricStatus, MetricSummary, MetricThresholds

# Metrics where "high value = potential problem" and unit is Percent.
_PERCENT_METRICS = {
    "CPUUtilization",
    "VolumeThroughputPercentage",
    "node_cpu_utilization",
    "node_memory_utilization",
    "pod_cpu_utilization",
}

# Metrics that represent error rates (Percent, but use error_rate thresholds).
_ERROR_RATE_METRICS = {"TotalErrorRate"}


def classify_metrics(
    summaries: list[MetricSummary],
    thresholds: MetricThresholds | None = None,
) -> list[MetricSummary]:
    """Set the status field on each MetricSummary based on thresholds.

    Fleet aggregates (resource_id=None) and per-resource summaries are both
    classified. Returns the same list for chaining.
    """
    thresholds = thresholds or MetricThresholds()
    for summary in summaries:
        summary.status = _classify_one(summary, thresholds)
    return summaries


def _classify_one(summary: MetricSummary, thresholds: MetricThresholds) -> MetricStatus:
    if summary.metric_name in _ERROR_RATE_METRICS:
        if summary.avg >= thresholds.critical_error_rate:
            return MetricStatus.CRITICAL
        if summary.avg >= thresholds.warning_error_rate:
            return MetricStatus.WARNING
        return MetricStatus.HEALTHY

    if summary.unit == "Percent" or summary.metric_name in _PERCENT_METRICS:
        if summary.avg >= thresholds.critical_pct:
            return MetricStatus.CRITICAL
        if summary.avg >= thresholds.warning_pct:
            return MetricStatus.WARNING
        return MetricStatus.HEALTHY

    # Count, Bytes, Milliseconds, etc. — informational, no threshold applied.
    return MetricStatus.HEALTHY
