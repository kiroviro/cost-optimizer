"""Heuristic recommendations analyzer.

Each _check_* function implements one heuristic and returns a list of
Recommendation objects. analyze_recommendations orchestrates all checks and
returns results sorted by estimated savings descending.

Savings estimates use real data only:
  - Per-resource: service total cost ÷ resource count (rough proxy)
  - Unattached EBS: volume size × published on-demand rate
  - EC2 rightsizing: CE Rightsizing API value when available
"""
from __future__ import annotations

from aws_cost_optimizer.models import (
    MetricSummary,
    Recommendation,
    RecommendationThresholds,
    classify_recommendation_severity,
)

# Published AWS EBS on-demand rates ($/GiB/month, us-east-1, as of 2025).
_EBS_COST_PER_GIB: dict[str, float] = {
    "gp2": 0.10,
    "gp3": 0.08,
    "io1": 0.125,
    "io2": 0.138,
    "st1": 0.045,
    "sc1": 0.025,
    "standard": 0.05,
}

_BYTES_PER_GIB = 1024 ** 3

# CE service name → display name (used by RI/SP check functions).
_RI_SERVICE_DISPLAY: dict[str, str] = {
    "Amazon EC2": "EC2",
    "Amazon RDS": "RDS",
    "Amazon Redshift": "Redshift",
    "Amazon ElastiCache": "ElastiCache",
    "Amazon OpenSearch Service": "OpenSearch",
    "Amazon DynamoDB": "DynamoDB",
    "Amazon MemoryDB for Redis": "MemoryDB",
}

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
    """
    thresholds = thresholds or RecommendationThresholds()
    index = _build_index(metrics)
    by_service = _group_by_service(index)

    recs: list[Recommendation] = []
    recs.extend(_check_idle_ec2(index, by_service, service_costs, thresholds))
    recs.extend(_check_oversized_ec2(index, by_service, service_costs, rightsizing, thresholds))
    recs.extend(_check_idle_rds(index, by_service, service_costs, thresholds))
    recs.extend(_check_high_lambda_errors(index, by_service, service_costs, thresholds))
    recs.extend(_check_stale_lambda(index, by_service, service_costs, thresholds))
    recs.extend(_check_unattached_ebs(unattached_volumes, thresholds))
    recs.extend(_check_low_throughput_ebs(index, by_service, service_costs, thresholds))
    recs.extend(_check_underutilized_eks(index, by_service, service_costs, thresholds))
    recs.extend(_check_large_s3(index, by_service, service_costs, thresholds))
    recs.extend(_check_idle_alb(index, by_service, service_costs, thresholds))
    recs.extend(_check_high_nat_transfer(index, by_service, service_costs, thresholds))
    recs.extend(_check_high_cloudfront_errors(index, by_service, service_costs, thresholds))
    recs.extend(_check_underutilized_ris(ri_utilization or [], thresholds))
    recs.extend(_check_underutilized_sps(sp_utilization or [], thresholds))
    recs.extend(_check_ri_purchase_opportunity(ri_purchase_recs or [], thresholds))
    recs.extend(_check_sp_purchase_opportunity(sp_purchase_recs or [], thresholds))

    return sorted(recs, key=lambda r: -r.estimated_savings)


# ── Indexing helpers ──────────────────────────────────────────────────────────

def _build_index(
    metrics: list[MetricSummary],
) -> dict[str, dict[str, MetricSummary]]:
    """Index per-resource metrics as {resource_id: {metric_name: summary}}."""
    index: dict[str, dict[str, MetricSummary]] = {}
    for m in metrics:
        if m.resource_id is None:
            continue
        index.setdefault(m.resource_id, {})[m.metric_name] = m
    return index


def _group_by_service(
    index: dict[str, dict[str, MetricSummary]],
) -> dict[str, list[str]]:
    """Map service display name → list of resource_ids."""
    by_service: dict[str, list[str]] = {}
    for rid, metric_map in index.items():
        service = next(iter(metric_map.values())).service
        by_service.setdefault(service, []).append(rid)
    return by_service


def _per_resource_savings(service_cost: float, count: int) -> float:
    return round(service_cost / count, 2) if count > 0 else 0.0


# ── Heuristic functions ───────────────────────────────────────────────────────

def _check_idle_ec2(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("EC2", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("EC2", 0.0), len(ids))
    recs = []
    for rid in ids:
        cpu = index[rid].get("CPUUtilization")
        if cpu and cpu.avg < thresholds.idle_cpu_pct:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=cpu.resource_name,
                service="EC2",
                heuristic="idle_ec2",
                title="Idle EC2 instance",
                detail=f"avg CPU {cpu.avg:.1f}% — consider stopping or terminating",
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_oversized_ec2(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    rightsizing: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("EC2", [])
    if not ids:
        return []

    # Build rightsizing savings lookup from CE API: instance_id → monthly savings
    rs_savings: dict[str, float] = {}
    for r in rightsizing:
        iid = r.get("CurrentInstance", {}).get("ResourceId", "")
        if not iid:
            continue
        if r.get("RightsizingType") == "TERMINATE":
            val = float(r.get("CurrentInstance", {}).get("MonthlyCost", 0) or 0)
        else:
            targets = r.get("ModifyRecommendationDetail", {}).get("TargetInstances", [])
            val = float(targets[0].get("EstimatedMonthlySavings", 0) or 0) if targets else 0.0
        rs_savings[iid] = val

    default_savings = _per_resource_savings(service_costs.get("EC2", 0.0), len(ids))
    recs = []
    for rid in ids:
        cpu = index[rid].get("CPUUtilization")
        if not cpu:
            continue
        # Only flag as oversized if NOT already in the idle range
        if thresholds.idle_cpu_pct <= cpu.avg < thresholds.underutilized_cpu_pct:
            savings = rs_savings.get(rid, default_savings)
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=cpu.resource_name,
                service="EC2",
                heuristic="oversized_ec2",
                title="Oversized EC2 instance",
                detail=f"avg CPU {cpu.avg:.1f}% — consider downsizing to a smaller instance type",
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_idle_rds(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("RDS", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("RDS", 0.0), len(ids))
    recs = []
    for rid in ids:
        cpu = index[rid].get("CPUUtilization")
        conns = index[rid].get("DatabaseConnections")
        if (
            cpu and cpu.avg < thresholds.idle_cpu_pct
            and conns and conns.avg < thresholds.idle_connections
        ):
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=cpu.resource_name,
                service="RDS",
                heuristic="idle_rds",
                title="Idle RDS instance",
                detail=(
                    f"avg CPU {cpu.avg:.1f}%, avg connections {conns.avg:.0f} "
                    "— consider stopping or deleting"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_high_lambda_errors(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("Lambda", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("Lambda", 0.0), len(ids))
    recs = []
    for rid in ids:
        invocations = index[rid].get("Invocations")
        errors = index[rid].get("Errors")
        if not invocations or not errors or invocations.avg == 0:
            continue
        # Skip stale functions — stale_lambda is the more actionable recommendation.
        if invocations.avg < thresholds.stale_invocations_threshold:
            continue
        error_rate_pct = (errors.avg / invocations.avg) * 100
        if error_rate_pct > thresholds.high_error_rate_pct:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=invocations.resource_name,
                service="Lambda",
                heuristic="high_lambda_errors",
                title="High Lambda error rate",
                detail=(
                    f"error rate {error_rate_pct:.1f}% "
                    "— investigate failures to reduce wasted compute"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_stale_lambda(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("Lambda", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("Lambda", 0.0), len(ids))
    recs = []
    for rid in ids:
        invocations = index[rid].get("Invocations")
        if invocations and invocations.avg < thresholds.stale_invocations_threshold:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=invocations.resource_name,
                service="Lambda",
                heuristic="stale_lambda",
                title="Stale Lambda function",
                detail=(
                    f"avg {invocations.avg:.2f} invocations/period "
                    "— function may be unused; consider deleting"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_unattached_ebs(
    volumes: list[dict],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    recs = []
    for vol in volumes:
        vid = vol.get("VolumeId", "")
        if not vid:
            continue
        size_gib = vol.get("Size", 0)
        vol_type = vol.get("VolumeType", "gp2")
        name = next((t["Value"] for t in vol.get("Tags", []) if t["Key"] == "Name"), None)
        savings = round(size_gib * _EBS_COST_PER_GIB.get(vol_type, 0.10), 2)
        recs.append(Recommendation(
            resource_id=vid,
            resource_name=name,
            service="EBS",
            heuristic="unattached_ebs",
            title="Unattached EBS volume",
            detail=f"{size_gib} GiB {vol_type} — not attached to any instance; consider deleting",
            estimated_savings=savings,
            severity=classify_recommendation_severity(savings, thresholds),
        ))
    return recs


def _check_low_throughput_ebs(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("EBS", [])
    if not ids:
        return []
    # EBS is billed under EC2; fall back to EC2 cost if no dedicated EBS entry.
    ebs_cost = service_costs.get("EBS", service_costs.get("EC2", 0.0))
    savings = _per_resource_savings(ebs_cost, len(ids))
    recs = []
    for rid in ids:
        tp = index[rid].get("VolumeThroughputPercentage")
        if tp and tp.avg < thresholds.low_throughput_pct:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=tp.resource_name,
                service="EBS",
                heuristic="low_throughput_ebs",
                title="Low-throughput EBS volume",
                detail=(
                    f"avg throughput {tp.avg:.1f}% "
                    "— consider downgrading to gp3 or a lower-cost volume type"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_underutilized_eks(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("EKS", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("EKS", 0.0), len(ids))
    recs = []
    for rid in ids:
        cpu = index[rid].get("node_cpu_utilization")
        mem = index[rid].get("node_memory_utilization")
        if cpu and cpu.avg < thresholds.idle_cpu_pct and mem and mem.avg < thresholds.idle_memory_pct:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=cpu.resource_name,
                service="EKS",
                heuristic="underutilized_eks",
                title="Underutilized EKS cluster",
                detail=(
                    f"node CPU {cpu.avg:.1f}%, memory {mem.avg:.1f}% "
                    "— consider scaling down node groups or enabling Karpenter"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_large_s3(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("S3", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("S3", 0.0), len(ids))
    threshold_bytes = thresholds.large_bucket_gb * _BYTES_PER_GIB
    recs = []
    for rid in ids:
        size = index[rid].get("BucketSizeBytes")
        if size and size.avg > threshold_bytes:
            size_gib = size.avg / _BYTES_PER_GIB
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=size.resource_name,
                service="S3",
                heuristic="large_s3",
                title="Large S3 bucket",
                detail=(
                    f"{size_gib:.0f} GiB — review lifecycle policies; "
                    "consider S3 Intelligent-Tiering or Glacier for infrequently accessed data"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_idle_alb(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("ALB", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("ALB", 0.0), len(ids))
    recs = []
    for rid in ids:
        req = index[rid].get("RequestCount")
        if req and req.avg < thresholds.idle_alb_requests:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=req.resource_name,
                service="ALB",
                heuristic="idle_alb",
                title="Idle Application Load Balancer",
                detail=(
                    f"avg {req.avg:.2f} requests/period "
                    "— load balancer may be unused; consider deleting"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_high_nat_transfer(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("NAT Gateway", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("NAT Gateway", 0.0), len(ids))
    threshold_bytes = thresholds.high_nat_bytes_gb * _BYTES_PER_GIB
    recs = []
    for rid in ids:
        tx = index[rid].get("BytesInFromSource")
        if tx and tx.avg > threshold_bytes:
            transfer_gib = tx.avg / _BYTES_PER_GIB
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=tx.resource_name,
                service="NAT Gateway",
                heuristic="high_nat_transfer",
                title="High NAT Gateway data transfer",
                detail=(
                    f"avg {transfer_gib:.1f} GiB/period — consider VPC Gateway Endpoints "
                    "for S3/DynamoDB or Interface Endpoints for other services"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


def _check_high_cloudfront_errors(
    index: dict[str, dict[str, MetricSummary]],
    by_service: dict[str, list[str]],
    service_costs: dict[str, float],
    thresholds: RecommendationThresholds,
) -> list[Recommendation]:
    ids = by_service.get("CloudFront", [])
    if not ids:
        return []
    savings = _per_resource_savings(service_costs.get("CloudFront", 0.0), len(ids))
    recs = []
    for rid in ids:
        err = index[rid].get("TotalErrorRate")
        if err and err.avg > thresholds.high_error_rate_pct:
            recs.append(Recommendation(
                resource_id=rid,
                resource_name=err.resource_name,
                service="CloudFront",
                heuristic="high_cloudfront_errors",
                title="High CloudFront error rate",
                detail=(
                    f"avg error rate {err.avg:.1f}% — investigate origin errors "
                    "to reduce failed requests and unnecessary data transfer costs"
                ),
                estimated_savings=savings,
                severity=classify_recommendation_severity(savings, thresholds),
            ))
    return recs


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
        display = _RI_SERVICE_DISPLAY.get(service, service)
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
        display = _RI_SERVICE_DISPLAY.get(service, service)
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
