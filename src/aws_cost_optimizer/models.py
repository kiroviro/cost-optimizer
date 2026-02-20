from dataclasses import dataclass, field
from datetime import date
from enum import Enum


class Severity(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


# Ascending rank used for severity comparisons and filtering.
SEVERITY_RANK: dict["Severity", int] = {Severity.LOW: 0, Severity.MEDIUM: 1, Severity.HIGH: 2}


@dataclass
class SeverityThresholds:
    """Thresholds for classifying cost anomaly severity.

    A service hits a severity level if *either* the % change OR the absolute
    dollar change meets the threshold — whichever dimension is higher wins.
    Only upward cost movements (delta_dollars > 0) can be MEDIUM or HIGH.
    """
    medium_pct: float = 20.0
    high_pct: float = 50.0
    medium_dollars: float = 500.0
    high_dollars: float = 2000.0


def classify_severity(
    delta_pct: float, delta_dollars: float, thresholds: SeverityThresholds
) -> Severity:
    """Classify severity using the higher of % change or absolute $ change.

    Only upward cost movements (delta_dollars > 0) can be MEDIUM or HIGH.
    """
    if delta_dollars <= 0:
        return Severity.LOW
    if delta_pct >= thresholds.high_pct or delta_dollars >= thresholds.high_dollars:
        return Severity.HIGH
    if delta_pct >= thresholds.medium_pct or delta_dollars >= thresholds.medium_dollars:
        return Severity.MEDIUM
    return Severity.LOW


@dataclass
class DailyCost:
    date: date
    total_cost: float
    currency: str


@dataclass
class ServiceCost:
    service: str
    period_start: date
    period_end: date
    cost: float
    currency: str


@dataclass
class CostTrend:
    service: str
    current_cost: float
    prior_cost: float
    delta_pct: float
    severity: Severity


class MetricStatus(str, Enum):
    HEALTHY = "HEALTHY"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


# Ascending rank used for metric status comparisons and per-resource row sorting.
METRIC_STATUS_RANK: dict["MetricStatus", int] = {
    MetricStatus.HEALTHY: 0,
    MetricStatus.WARNING: 1,
    MetricStatus.CRITICAL: 2,
}


@dataclass
class MetricThresholds:
    """Thresholds for classifying CloudWatch utilization metrics."""
    warning_pct: float = 60.0
    critical_pct: float = 80.0
    warning_error_rate: float = 1.0
    critical_error_rate: float = 5.0


@dataclass
class MetricSummary:
    """Aggregated CloudWatch metric for a service or individual resource.

    resource_id is None for fleet-level aggregates (one row per service+metric).
    """
    service: str          # e.g. "EC2", "RDS"
    metric_name: str      # e.g. "CPUUtilization"
    unit: str             # e.g. "Percent", "Count", "Bytes"
    avg: float
    max: float
    min: float
    resource_id: str | None = None    # None → fleet aggregate
    resource_name: str | None = None  # human-readable (Name tag, function name…)
    status: MetricStatus = field(default=MetricStatus.HEALTHY)
