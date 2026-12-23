from dataclasses import dataclass, field
from datetime import date, datetime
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
    region: str | None = None         # region of the resource; None → fleet aggregate


# ── Recommendations ───────────────────────────────────────────────────────────

@dataclass
class RecommendationThresholds:
    """Thresholds for heuristic recommendation checks."""
    # Utilization / activity thresholds
    idle_cpu_pct: float = 5.0            # EC2/RDS/EKS avg CPU below this → idle
    underutilized_cpu_pct: float = 20.0  # EC2 avg CPU below this → rightsizing candidate
    idle_memory_pct: float = 20.0        # EKS avg node memory below this → underutilized
    idle_connections: float = 5.0        # RDS avg connections below this → idle
    high_error_rate_pct: float = 5.0     # Lambda/CloudFront error rate above this → flagged
    stale_invocations_threshold: float = 1.0  # Lambda avg invocations/period below this → stale
    low_throughput_pct: float = 10.0     # EBS avg throughput % below this → low-throughput
    large_bucket_gb: float = 1000.0      # S3 bucket size above this (GiB) → flagged
    high_nat_bytes_gb: float = 100.0     # NAT Gateway avg bytes/period above this (GiB) → flagged
    idle_alb_requests: float = 1.0       # ALB avg requests/period below this → idle
    # Commitment (RI / Savings Plans) thresholds
    ri_utilization_threshold_pct: float = 80.0   # RI utilization below this → underutilized
    sp_utilization_threshold_pct: float = 80.0   # SP utilization below this → underutilized
    # Severity thresholds (by estimated monthly savings)
    medium_savings: float = 100.0        # $100+/month → MEDIUM
    high_savings: float = 500.0          # $500+/month → HIGH


# EBS list prices in $ per GiB-month, used to price unattached volumes. These
# defaults are the us-east-1 prices; all but "standard" match the examples on
# the AWS EBS pricing page as of December 2026. Prices differ by region:
# override them with `volume_prices` in config.yaml.
DEFAULT_VOLUME_PRICES: dict[str, float] = {
    "gp2": 0.10,
    "gp3": 0.08,
    "io1": 0.125,
    "io2": 0.125,
    "st1": 0.045,
    "sc1": 0.015,
    "standard": 0.05,
}

# Cost Explorer service name → display name, for every service the Reserved
# Instance checks cover. The keys are the names the CE reservation APIs accept.
RI_SERVICE_DISPLAY: dict[str, str] = {
    "Amazon Elastic Compute Cloud - Compute": "EC2",
    "Amazon Relational Database Service": "RDS",
    "Amazon Redshift": "Redshift",
    "Amazon ElastiCache": "ElastiCache",
    "Amazon OpenSearch Service": "OpenSearch",
    "Amazon MemoryDB": "MemoryDB",
    "Amazon DynamoDB": "DynamoDB",
}


@dataclass
class Recommendation:
    """A single cost optimization recommendation for a specific resource."""
    resource_id: str
    service: str           # e.g. "EC2", "EBS", "Lambda"
    heuristic: str         # e.g. "idle_ec2", "unattached_ebs"
    title: str             # e.g. "Idle EC2 instance"
    detail: str            # human-readable explanation with metric values
    estimated_savings: float  # $/month; 0.0 if unknown
    severity: Severity
    resource_name: str | None = None
    region: str | None = None  # None for account-wide findings (RI / Savings Plans)


# ── Tag coverage ──────────────────────────────────────────────────────────────

@dataclass
class ServiceTagGap:
    """Tag coverage for a single service under one tag key."""
    service: str
    total_cost: float
    untagged_cost: float
    untagged_pct: float   # 0–100


@dataclass
class TagCoverage:
    """Tag coverage summary for one required tag key."""
    tag_key: str
    total_cost: float
    untagged_cost: float
    untagged_pct: float   # 0–100
    by_service: list[ServiceTagGap]  # sorted by untagged_cost descending


# ── CloudTrail change correlation ─────────────────────────────────────────────

@dataclass
class ChangeEvent:
    """A single infrastructure change event from CloudTrail."""
    event_time: datetime
    event_name: str
    username: str
    resources: list[str]  # resource names / ARNs
    region: str | None = None  # region whose CloudTrail recorded the event


@dataclass
class CorrelatedAnomaly:
    """A cost anomaly trend paired with the infrastructure changes that may explain it."""
    trend: CostTrend
    window_start: date
    window_end: date
    events: list[ChangeEvent]  # sorted by event_time descending


def classify_recommendation_severity(
    estimated_savings: float,
    thresholds: RecommendationThresholds,
) -> Severity:
    """Classify recommendation severity based on estimated monthly savings."""
    if estimated_savings >= thresholds.high_savings:
        return Severity.HIGH
    if estimated_savings >= thresholds.medium_savings:
        return Severity.MEDIUM
    return Severity.LOW
