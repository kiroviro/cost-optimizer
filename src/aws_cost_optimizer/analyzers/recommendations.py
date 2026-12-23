"""Heuristic recommendations analyzer.

Each per-resource heuristic is one small check function listed in
_METRIC_CHECKS; _check_metrics runs them and prices the findings. The RI and
Savings Plans checks work on account-level data. analyze_recommendations
orchestrates all checks and returns results sorted by estimated savings
descending.

Savings estimates use real data only:
  - Per-resource: the service's own spend ÷ resource count (rough proxy, an
    upper bound). No spend figure for the service → savings unknown (0.0).
  - Unattached EBS: volume size × list price (us-east-1 by default,
    `volume_prices` in config.yaml for another region)
  - EC2 rightsizing: CE Rightsizing API value when available
"""
from __future__ import annotations

from typing import NamedTuple

from aws_cost_optimizer.models import (
    DEFAULT_VOLUME_PRICES,
    RI_SERVICE_DISPLAY,
    MetricSummary,
    Recommendation,
    RecommendationThresholds,
    classify_recommendation_severity,
)

_BYTES_PER_GIB = 1024 ** 3

_SP_TYPE_DISPLAY: dict[str, str] = {
    "COMPUTE_SP": "Compute Savings Plan",
    "EC2_INSTANCE_SP": "EC2 Instance Savings Plan",
    "SAGEMAKER_SP": "SageMaker Savings Plan",
}


def analyze_recommendations(
    metrics: list[MetricSummary],
    service_costs: dict[str, float],
    unattached_volumes: list[dict],
    rightsizing: list[dict],
    thresholds: RecommendationThresholds | None = None,
    ri_utilization: list[dict] | None = None,
    sp_utilization: list[dict] | None = None,
    ri_purchase_recs: list[dict] | None = None,
    sp_purchase_recs: list[dict] | None = None,
    volume_prices: dict[str, float] | None = None,
) -> list[Recommendation]:
    """Run all heuristics and return recommendations sorted by estimated savings (descending).

    Args:
        metrics: Per-resource MetricSummary objects from CloudWatchCollector.
                 Fleet aggregates (resource_id=None) are ignored.
        service_costs: Estimated monthly cost per service, keyed by display name
                       ("EC2", "RDS", "Lambda", …). Used as savings upper bound.
        unattached_volumes: Raw EC2 describe_volumes responses (state=available).
        rightsizing: Raw CE Rightsizing API responses for EC2.
        thresholds: Classification thresholds; uses defaults if None.
        ri_utilization: Per-service RI utilization dicts from get_ri_utilization().
        sp_utilization: Account-level SP utilization dicts from get_sp_utilization().
        ri_purchase_recs: RI purchase recommendation dicts from get_ri_purchase_recommendations().
        sp_purchase_recs: SP purchase recommendation dicts from get_sp_purchase_recommendations().
        volume_prices: EBS list prices in $ per GiB-month by volume type;
                       uses DEFAULT_VOLUME_PRICES (us-east-1) if None.
    """
    thresholds = thresholds or RecommendationThresholds()

    recs: list[Recommendation] = []
    recs.extend(_check_metrics(metrics, service_costs, rightsizing, thresholds))
    recs.extend(
        _check_unattached_ebs(unattached_volumes, thresholds, volume_prices or DEFAULT_VOLUME_PRICES)
    )
    recs.extend(_check_underutilized_ris(ri_utilization or [], thresholds))
    recs.extend(_check_underutilized_sps(sp_utilization or [], thresholds))
    recs.extend(_check_ri_purchase_opportunity(ri_purchase_recs or [], thresholds))
    recs.extend(_check_sp_purchase_opportunity(sp_purchase_recs or [], thresholds))

    return sorted(recs, key=lambda r: -r.estimated_savings)


def total_estimated_savings(
    recommendations: list[Recommendation], total_spend: float | None
) -> float:
    """Sum of the estimates, never more than the account's spend for the period.

    The estimates are upper bounds and can overlap (an idle instance and a
    Savings Plan for the same instance), so their plain sum can exceed the bill.
    """
    total = sum(r.estimated_savings for r in recommendations)
    if total_spend is None:
        return total
    return min(total, total_spend)


# ── Per-resource metric checks ────────────────────────────────────────────────

# The metrics of one resource: metric name → summary.
ResourceMetrics = dict[str, MetricSummary]


class _Finding(NamedTuple):
    """What a check found on one resource. `subject` is the metric that names it."""
    subject: MetricSummary
    heuristic: str
    title: str
    detail: str


def _resources_by_service(metrics: list[MetricSummary]) -> dict[str, list[ResourceMetrics]]:
    """Group per-resource metrics as {service: [metrics of one resource, ...]}.

    A resource is identified by service, region and id: Lambda functions, RDS
    instances and EKS clusters can carry the same name in several regions.
    Fleet aggregates (resource_id=None) are ignored.
    """
    resources: dict[tuple, ResourceMetrics] = {}
    for metric in metrics:
        if metric.resource_id is None:
            continue
        key = (metric.service, metric.region, metric.resource_id)
        resources.setdefault(key, {})[metric.metric_name] = metric

    by_service: dict[str, list[ResourceMetrics]] = {}
    for (service, _, _), resource in resources.items():
        by_service.setdefault(service, []).append(resource)
    return by_service


def _per_resource_savings(service_cost: float, count: int) -> float:
    return round(service_cost / count, 2) if count > 0 else 0.0


def _rightsizing_savings(rightsizing: list[dict]) -> dict[str, float]:
    """Monthly savings per instance id, as estimated by the CE Rightsizing API."""
    savings: dict[str, float] = {}
    for item in rightsizing:
        current = item.get("CurrentInstance", {})
        instance_id = current.get("ResourceId", "")
        if not instance_id:
            continue
        if item.get("RightsizingType") == "TERMINATE":
            savings[instance_id] = float(current.get("MonthlyCost", 0) or 0)
            continue
        targets = item.get("ModifyRecommendationDetail", {}).get("TargetInstances", [])
        savings[instance_id] = (
            float(targets[0].get("EstimatedMonthlySavings", 0) or 0) if targets else 0.0
        )
    return savings


def _idle_ec2(resource: ResourceMetrics, thresholds: RecommendationThresholds) -> _Finding | None:
    load = resource.get("CPUUtilization")
    if load and load.avg < thresholds.idle_cpu_pct:
        return _Finding(
            load, "idle_ec2", "Idle EC2 instance",
            f"avg CPU {load.avg:.1f}% — consider stopping or terminating",
        )
    return None


def _oversized_ec2(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    load = resource.get("CPUUtilization")
    # Only flag as oversized if NOT already in the idle range
    if load and thresholds.idle_cpu_pct <= load.avg < thresholds.underutilized_cpu_pct:
        return _Finding(
            load, "oversized_ec2", "Oversized EC2 instance",
            f"avg CPU {load.avg:.1f}% — consider downsizing to a smaller instance type",
        )
    return None


def _idle_rds(resource: ResourceMetrics, thresholds: RecommendationThresholds) -> _Finding | None:
    load = resource.get("CPUUtilization")
    connections = resource.get("DatabaseConnections")
    if (
        load and load.avg < thresholds.idle_cpu_pct
        and connections and connections.avg < thresholds.idle_connections
    ):
        return _Finding(
            load, "idle_rds", "Idle RDS instance",
            f"avg CPU {load.avg:.1f}%, avg connections {connections.avg:.0f} "
            "— consider stopping or deleting",
        )
    return None


def _high_lambda_errors(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    invocations = resource.get("Invocations")
    errors = resource.get("Errors")
    if not invocations or not errors or invocations.avg == 0:
        return None
    # Skip stale functions — stale_lambda is the more actionable recommendation.
    if invocations.avg < thresholds.stale_invocations_threshold:
        return None
    error_rate_pct = (errors.avg / invocations.avg) * 100
    if error_rate_pct > thresholds.high_error_rate_pct:
        return _Finding(
            invocations, "high_lambda_errors", "High Lambda error rate",
            f"error rate {error_rate_pct:.1f}% "
            "— investigate failures to reduce wasted compute",
        )
    return None


def _stale_lambda(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    invocations = resource.get("Invocations")
    if invocations and invocations.avg < thresholds.stale_invocations_threshold:
        return _Finding(
            invocations, "stale_lambda", "Stale Lambda function",
            f"avg {invocations.avg:.2f} invocations/period "
            "— function may be unused; consider deleting",
        )
    return None


def _low_throughput_ebs(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    throughput = resource.get("VolumeThroughputPercentage")
    if throughput and throughput.avg < thresholds.low_throughput_pct:
        return _Finding(
            throughput, "low_throughput_ebs", "Low-throughput EBS volume",
            f"avg throughput {throughput.avg:.1f}% "
            "— consider downgrading to gp3 or a lower-cost volume type",
        )
    return None


def _underutilized_eks(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    load = resource.get("node_cpu_utilization")
    memory = resource.get("node_memory_utilization")
    if (
        load and load.avg < thresholds.idle_cpu_pct
        and memory and memory.avg < thresholds.idle_memory_pct
    ):
        return _Finding(
            load, "underutilized_eks", "Underutilized EKS cluster",
            f"node CPU {load.avg:.1f}%, memory {memory.avg:.1f}% "
            "— consider scaling down node groups or enabling Karpenter",
        )
    return None


def _large_s3(resource: ResourceMetrics, thresholds: RecommendationThresholds) -> _Finding | None:
    size = resource.get("BucketSizeBytes")
    if size and size.avg > thresholds.large_bucket_gb * _BYTES_PER_GIB:
        return _Finding(
            size, "large_s3", "Large S3 bucket",
            f"{size.avg / _BYTES_PER_GIB:.0f} GiB — review lifecycle policies; "
            "consider S3 Intelligent-Tiering or Glacier for infrequently accessed data",
        )
    return None


def _idle_alb(resource: ResourceMetrics, thresholds: RecommendationThresholds) -> _Finding | None:
    requests = resource.get("RequestCount")
    if requests and requests.avg < thresholds.idle_alb_requests:
        return _Finding(
            requests, "idle_alb", "Idle Application Load Balancer",
            f"avg {requests.avg:.2f} requests/period "
            "— load balancer may be unused; consider deleting",
        )
    return None


def _high_nat_transfer(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    transfer = resource.get("BytesInFromSource")
    if transfer and transfer.avg > thresholds.high_nat_bytes_gb * _BYTES_PER_GIB:
        return _Finding(
            transfer, "high_nat_transfer", "High NAT Gateway data transfer",
            f"avg {transfer.avg / _BYTES_PER_GIB:.1f} GiB/period — consider VPC Gateway "
            "Endpoints for S3/DynamoDB or Interface Endpoints for other services",
        )
    return None


def _high_cloudfront_errors(
    resource: ResourceMetrics, thresholds: RecommendationThresholds
) -> _Finding | None:
    error_rate = resource.get("TotalErrorRate")
    if error_rate and error_rate.avg > thresholds.high_error_rate_pct:
        return _Finding(
            error_rate, "high_cloudfront_errors", "High CloudFront error rate",
            f"avg error rate {error_rate.avg:.1f}% — investigate origin errors "
            "to reduce failed requests and unnecessary data transfer costs",
        )
    return None


# (service, check), in report order. The checks of one service never overlap:
# a resource gets at most one finding per service.
_METRIC_CHECKS = [
    ("EC2", _idle_ec2),
    ("EC2", _oversized_ec2),
    ("RDS", _idle_rds),
    ("Lambda", _high_lambda_errors),
    ("Lambda", _stale_lambda),
    ("EBS", _low_throughput_ebs),
    ("EKS", _underutilized_eks),
    ("S3", _large_s3),
    ("ALB", _idle_alb),
    ("NAT Gateway", _high_nat_transfer),
    ("CloudFront", _high_cloudfront_errors),
]


def _check_metrics(
    metrics: list[MetricSummary],
    service_costs: dict[str, float],
    rightsizing: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    """Run every per-resource metric check and price each finding."""
    by_service = _resources_by_service(metrics)
    rightsizing_savings = _rightsizing_savings(rightsizing)

    found: list[Recommendation] = []
    for service, check in _METRIC_CHECKS:
        resources = by_service.get(service, [])
        # Rough proxy: the service's own spend split evenly over its resources.
        # A service without a cost entry gets 0, shown as "savings unknown";
        # it never borrows another service's spend.
        share = _per_resource_savings(service_costs.get(service, 0.0), len(resources))
        for resource in resources:
            finding = check(resource, thresholds)
            if finding is None:
                continue
            subject = finding.subject
            savings = share
            if finding.heuristic == "oversized_ec2":
                # Prefer the CE Rightsizing API estimate when it has this instance.
                savings = rightsizing_savings.get(subject.resource_id, share)
            found.append(Recommendation(
                resource_id=subject.resource_id,
                resource_name=subject.resource_name,
                region=subject.region,
                service=service,
                heuristic=finding.heuristic,
                title=finding.title,
                detail=finding.detail,
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return found


def _check_unattached_ebs(
    volumes: list[dict],
    thresholds: RecommendationThresholds,
    volume_prices: dict[str, float],
) -> list[Recommendation]:
    found: list[Recommendation] = []
    for volume in volumes:
        volume_id = volume.get("VolumeId", "")
        if not volume_id:
            continue
        size_gib = volume.get("Size", 0)
        volume_type = volume.get("VolumeType", "gp2")
        name = next((t["Value"] for t in volume.get("Tags", []) if t["Key"] == "Name"), None)
        savings = round(size_gib * volume_prices.get(volume_type, 0.10), 2)
        found.append(Recommendation(
            resource_id=volume_id,
            resource_name=name,
            region=volume.get("Region"),
            service="EBS",
            heuristic="unattached_ebs",
            title="Unattached EBS volume",
            detail=(
                f"{size_gib} GiB {volume_type} — not attached to any instance; "
                "consider deleting"
            ),
            estimated_savings=savings,
            severity=classify_recommendation_severity(savings, thresholds),
        ))
    return found


# ── Commitment checks (RI / Savings Plans) ────────────────────────────────────

def _check_underutilized_ris(
    ri_utilization: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    """Flag Reserved Instance pools whose utilization falls below the threshold."""
    recs = []
    for ri in ri_utilization:
        util_pct = ri.get("utilization_pct", 0.0)
        if util_pct >= thresholds.ri_utilization_threshold_pct:
            continue
        service = ri.get("service", "")
        display = RI_SERVICE_DISPLAY.get(service, service)
        unrealized = ri.get("unrealized_savings", 0.0)
        recs.append(Recommendation(
            resource_id=f"ri:{service}",
            resource_name=f"{display} Reserved Instances",
            service=display,
            heuristic="underutilized_ri",
            title=f"Underutilized {display} Reserved Instances",
            detail=(
                f"{util_pct:.1f}% utilized — "
                f"${unrealized:,.2f}/mo unrealized savings; "
                "consider selling unused capacity on the RI Marketplace or not renewing"
            ),
            estimated_savings=unrealized,
            severity=classify_recommendation_severity(unrealized, thresholds),
        ))
    return recs


def _check_underutilized_sps(
    sp_utilization: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    """Flag account-level Savings Plans utilization below the threshold."""
    recs = []
    for sp in sp_utilization:
        util_pct = sp.get("utilization_pct", 0.0)
        if util_pct >= thresholds.sp_utilization_threshold_pct:
            continue
        unused = sp.get("unused_commitment", 0.0)
        total = sp.get("total_commitment", 0.0)
        recs.append(Recommendation(
            resource_id="savings-plans",
            resource_name="Savings Plans (account)",
            service="Savings Plans",
            heuristic="underutilized_sp",
            title="Underutilized Savings Plans",
            detail=(
                f"{util_pct:.1f}% utilized (${unused:,.2f} unused of ${total:,.2f} committed) — "
                "consider reducing commitments at renewal or migrating workloads to cover more spend"
            ),
            estimated_savings=unused,
            severity=classify_recommendation_severity(unused, thresholds),
        ))
    return recs


def _check_ri_purchase_opportunity(
    ri_purchase_recs: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    """Surface CE RI purchase recommendations as actionable opportunities."""
    recs = []
    for rec in ri_purchase_recs:
        savings = rec.get("estimated_monthly_savings", 0.0)
        if savings <= 0:
            continue
        service = rec.get("service", "")
        display = RI_SERVICE_DISPLAY.get(service, service)
        count = rec.get("recommendation_count", 0)
        recs.append(Recommendation(
            resource_id=f"ri-opportunity:{service}",
            resource_name=f"{display} RI Purchase Opportunity",
            service=display,
            heuristic="ri_purchase_opportunity",
            title=f"Reserved Instance purchase opportunity ({display})",
            detail=(
                f"CE recommends {count} RI purchase(s) — "
                f"estimated savings ~${savings:,.2f}/mo; 1-year no-upfront term"
            ),
            estimated_savings=savings,
            severity=classify_recommendation_severity(savings, thresholds),
        ))
    return recs


def _check_sp_purchase_opportunity(
    sp_purchase_recs: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    """Surface CE Savings Plans purchase recommendations as actionable opportunities."""
    recs = []
    for rec in sp_purchase_recs:
        savings = rec.get("estimated_monthly_savings", 0.0)
        if savings <= 0:
            continue
        sp_type = rec.get("sp_type", "")
        display = _SP_TYPE_DISPLAY.get(sp_type, sp_type)
        hourly = rec.get("hourly_commitment", 0.0)
        recs.append(Recommendation(
            resource_id=f"sp-opportunity:{sp_type}",
            resource_name=f"{display} Purchase Opportunity",
            service="Savings Plans",
            heuristic="sp_purchase_opportunity",
            title=f"Savings Plan purchase opportunity ({display})",
            detail=(
                f"CE recommends ${hourly:.2f}/hr commitment — "
                f"estimated savings ~${savings:,.2f}/mo; 1-year no-upfront term"
            ),
            estimated_savings=savings,
            severity=classify_recommendation_severity(savings, thresholds),
        ))
    return recs
