"""Unit tests for the recommendations analyzer — no AWS calls required."""
import pytest

from aws_cost_optimizer.analyzers.recommendations import (
    analyze_recommendations,
    total_estimated_savings,
)
from aws_cost_optimizer.models import MetricSummary, Recommendation, RecommendationThresholds, Severity


DEFAULT = RecommendationThresholds(
    idle_cpu_pct=5.0,
    underutilized_cpu_pct=20.0,
    idle_memory_pct=20.0,
    idle_connections=5.0,
    high_error_rate_pct=5.0,
    stale_invocations_threshold=1.0,
    low_throughput_pct=10.0,
    large_bucket_gb=1.0,       # 1 GiB for test convenience
    high_nat_bytes_gb=1.0,     # 1 GiB for test convenience
    idle_alb_requests=1.0,
    medium_savings=100.0,
    high_savings=500.0,
)


def _metric(
    service: str,
    resource_id: str,
    metric_name: str,
    unit: str = "Percent",
    avg: float = 0.0,
    max: float = 0.0,
    min: float = 0.0,
    resource_name: str | None = None,
    region: str | None = None,
) -> MetricSummary:
    return MetricSummary(
        service=service,
        metric_name=metric_name,
        unit=unit,
        avg=avg,
        max=max,
        min=min,
        resource_id=resource_id,
        resource_name=resource_name or resource_id,
        region=region,
    )


def _run(
    metrics: list[MetricSummary] | None = None,
    service_costs: dict[str, float] | None = None,
    volumes: list[dict] | None = None,
    rightsizing: list[dict] | None = None,
    thresholds: RecommendationThresholds = DEFAULT,
    ri_utilization: list[dict] | None = None,
    sp_utilization: list[dict] | None = None,
    ri_purchase_recs: list[dict] | None = None,
    sp_purchase_recs: list[dict] | None = None,
) -> list[Recommendation]:
    return analyze_recommendations(
        metrics=metrics or [],
        service_costs=service_costs or {},
        unattached_volumes=volumes or [],
        rightsizing=rightsizing or [],
        thresholds=thresholds,
        ri_utilization=ri_utilization,
        sp_utilization=sp_utilization,
        ri_purchase_recs=ri_purchase_recs,
        sp_purchase_recs=sp_purchase_recs,
    )


def _heuristics(recs: list[Recommendation]) -> list[str]:
    return [r.heuristic for r in recs]


# ---------------------------------------------------------------------------
# analyze_recommendations — top-level behaviour
# ---------------------------------------------------------------------------

class TestAnalyzeRecommendations:
    def test_empty_input_returns_empty(self) -> None:
        assert _run() == []

    def test_same_name_in_two_regions_is_two_resources(self) -> None:
        metrics = [
            _metric("Lambda", "api", "Invocations", avg=0.0, region="eu-central-1"),
            _metric("Lambda", "api", "Invocations", avg=0.0, region="us-west-2"),
        ]
        found = _run(metrics=metrics, service_costs={"Lambda": 100.0})
        assert sorted(r.region for r in found) == ["eu-central-1", "us-west-2"]
        assert [r.estimated_savings for r in found] == [50.0, 50.0]

    @pytest.mark.parametrize(
        ("total_spend", "expected"),
        [
            (None, 900.0),    # spend unknown: plain sum
            (5000.0, 900.0),  # sum below the bill: unchanged
            (700.0, 700.0),   # overlapping estimates: never more than the bill
        ],
    )
    def test_total_savings_never_exceed_total_spend(self, total_spend, expected) -> None:
        found = [
            Recommendation("i-001", "EC2", "idle_ec2", "Idle", "", savings, Severity.HIGH)
            for savings in (600.0, 300.0)
        ]
        assert total_estimated_savings(found, total_spend) == pytest.approx(expected)

    def test_unattached_volume_keeps_its_region(self) -> None:
        found = _run(volumes=[{"VolumeId": "vol-1", "Size": 10, "Region": "eu-central-1"}])
        assert found[0].region == "eu-central-1"

    def test_results_sorted_by_savings_descending(self) -> None:
        metrics = [
            _metric("EC2", "i-001", "CPUUtilization", avg=2.0),
            _metric("EC2", "i-002", "CPUUtilization", avg=3.0),
        ]
        recs = _run(metrics=metrics, service_costs={"EC2": 100.0})
        # Both flagged; savings are equal so order is stable
        assert len(recs) >= 1
        for i in range(len(recs) - 1):
            assert recs[i].estimated_savings >= recs[i + 1].estimated_savings

    def test_none_thresholds_uses_defaults(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=2.0)]
        recs = analyze_recommendations(
            metrics=metrics,
            service_costs={"EC2": 200.0},
            unattached_volumes=[],
            rightsizing=[],
            thresholds=None,
        )
        assert any(r.heuristic == "idle_ec2" for r in recs)

    def test_fleet_aggregates_ignored(self) -> None:
        # resource_id=None means fleet aggregate — should not generate recommendations
        fleet = MetricSummary(
            service="EC2", metric_name="CPUUtilization", unit="Percent",
            avg=1.0, max=2.0, min=0.5, resource_id=None,
        )
        recs = _run(metrics=[fleet], service_costs={"EC2": 1000.0})
        assert recs == []


# ---------------------------------------------------------------------------
# _check_idle_ec2
# ---------------------------------------------------------------------------

class TestCheckIdleEc2:
    def test_flags_idle_instance(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=2.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        idle = [r for r in recs if r.heuristic == "idle_ec2"]
        assert len(idle) == 1
        assert idle[0].resource_id == "i-001"
        assert idle[0].estimated_savings == pytest.approx(200.0)

    def test_skips_active_instance(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=50.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        assert not any(r.heuristic == "idle_ec2" for r in recs)

    def test_at_boundary_not_flagged(self) -> None:
        # avg == idle_cpu_pct should NOT be flagged (strictly less-than)
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=5.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "idle_ec2" for r in recs)

    def test_savings_split_across_instances(self) -> None:
        metrics = [
            _metric("EC2", "i-001", "CPUUtilization", avg=2.0),
            _metric("EC2", "i-002", "CPUUtilization", avg=3.0),
        ]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        idle = [r for r in recs if r.heuristic == "idle_ec2"]
        assert len(idle) == 2
        for r in idle:
            assert r.estimated_savings == pytest.approx(100.0)

    def test_no_cpu_metric_skipped(self) -> None:
        metrics = [_metric("EC2", "i-001", "NetworkIn", unit="Bytes", avg=100.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        assert not any(r.heuristic == "idle_ec2" for r in recs)

    def test_high_savings_gives_high_severity(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=1.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 1000.0})
        idle = [r for r in recs if r.heuristic == "idle_ec2"]
        assert idle[0].severity == Severity.HIGH

    def test_low_savings_gives_low_severity(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=1.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 10.0})
        idle = [r for r in recs if r.heuristic == "idle_ec2"]
        assert idle[0].severity == Severity.LOW


# ---------------------------------------------------------------------------
# _check_oversized_ec2
# ---------------------------------------------------------------------------

class TestCheckOversizedEc2:
    def test_flags_underutilized_instance(self) -> None:
        # CPU between idle_cpu_pct and underutilized_cpu_pct
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=10.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        oversized = [r for r in recs if r.heuristic == "oversized_ec2"]
        assert len(oversized) == 1

    def test_idle_instance_not_double_flagged(self) -> None:
        # Below idle_cpu_pct → idle_ec2 only, NOT oversized_ec2
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=2.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        assert not any(r.heuristic == "oversized_ec2" for r in recs)

    def test_active_instance_not_flagged(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=50.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "oversized_ec2" for r in recs)

    def test_rightsizing_savings_used_when_available(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=10.0)]
        rightsizing = [{
            "CurrentInstance": {"ResourceId": "i-001", "MonthlyCost": "100.00"},
            "RightsizingType": "MODIFY",
            "ModifyRecommendationDetail": {
                "TargetInstances": [{"EstimatedMonthlySavings": "45.00"}]
            },
        }]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0}, rightsizing=rightsizing)
        oversized = [r for r in recs if r.heuristic == "oversized_ec2"]
        assert len(oversized) == 1
        assert oversized[0].estimated_savings == pytest.approx(45.0)

    def test_terminate_type_uses_monthly_cost(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=10.0)]
        rightsizing = [{
            "CurrentInstance": {"ResourceId": "i-001", "MonthlyCost": "150.00"},
            "RightsizingType": "TERMINATE",
        }]
        # service_costs default would give $400/1=$400; rightsizing branch should give $150
        recs = _run(metrics=metrics, service_costs={"EC2": 400.0}, rightsizing=rightsizing)
        oversized = [r for r in recs if r.heuristic == "oversized_ec2"]
        assert oversized[0].estimated_savings == pytest.approx(150.0)

    def test_falls_back_to_default_when_not_in_rightsizing(self) -> None:
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=10.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 300.0}, rightsizing=[])
        oversized = [r for r in recs if r.heuristic == "oversized_ec2"]
        assert oversized[0].estimated_savings == pytest.approx(300.0)


# ---------------------------------------------------------------------------
# _check_idle_rds
# ---------------------------------------------------------------------------

class TestCheckIdleRds:
    def test_flags_when_both_cpu_and_connections_low(self) -> None:
        metrics = [
            _metric("RDS", "db-01", "CPUUtilization", avg=2.0),
            _metric("RDS", "db-01", "DatabaseConnections", unit="Count", avg=1.0),
        ]
        recs = _run(metrics=metrics, service_costs={"RDS": 300.0})
        assert any(r.heuristic == "idle_rds" for r in recs)

    def test_skips_when_connections_high(self) -> None:
        metrics = [
            _metric("RDS", "db-01", "CPUUtilization", avg=2.0),
            _metric("RDS", "db-01", "DatabaseConnections", unit="Count", avg=50.0),
        ]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "idle_rds" for r in recs)

    def test_skips_when_cpu_high(self) -> None:
        metrics = [
            _metric("RDS", "db-01", "CPUUtilization", avg=40.0),
            _metric("RDS", "db-01", "DatabaseConnections", unit="Count", avg=1.0),
        ]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "idle_rds" for r in recs)

    def test_skips_when_missing_connections_metric(self) -> None:
        metrics = [_metric("RDS", "db-01", "CPUUtilization", avg=2.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "idle_rds" for r in recs)


# ---------------------------------------------------------------------------
# _check_high_lambda_errors
# ---------------------------------------------------------------------------

class TestCheckHighLambdaErrors:
    def test_flags_high_error_rate(self) -> None:
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=100.0),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=10.0),
        ]
        recs = _run(metrics=metrics, service_costs={"Lambda": 50.0})
        assert any(r.heuristic == "high_lambda_errors" for r in recs)

    def test_skips_low_error_rate(self) -> None:
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=100.0),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=1.0),
        ]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "high_lambda_errors" for r in recs)

    def test_skips_zero_invocations(self) -> None:
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=0.0),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=5.0),
        ]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "high_lambda_errors" for r in recs)

    def test_error_rate_computed_correctly(self) -> None:
        # 6 errors / 100 invocations = 6% > 5% threshold
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=100.0),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=6.0),
        ]
        recs = _run(metrics=metrics, service_costs={"Lambda": 100.0})
        assert any(r.heuristic == "high_lambda_errors" for r in recs)

    def test_exactly_at_threshold_not_flagged(self) -> None:
        # 5.0 errors / 100 = 5.0% == threshold → not flagged (strictly greater-than)
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=100.0),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=5.0),
        ]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "high_lambda_errors" for r in recs)

    def test_stale_function_not_double_flagged_as_high_error(self) -> None:
        # Function with near-zero invocations AND high error rate:
        # stale_lambda takes priority; high_lambda_errors should be suppressed.
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=0.1),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=0.09),
        ]
        recs = _run(metrics=metrics, service_costs={"Lambda": 50.0})
        heuristics = {r.heuristic for r in recs}
        assert "stale_lambda" in heuristics
        assert "high_lambda_errors" not in heuristics


# ---------------------------------------------------------------------------
# _check_stale_lambda
# ---------------------------------------------------------------------------

class TestCheckStaleLambda:
    def test_flags_stale_function(self) -> None:
        metrics = [_metric("Lambda", "fn-unused", "Invocations", unit="Count", avg=0.1)]
        recs = _run(metrics=metrics, service_costs={"Lambda": 50.0})
        assert any(r.heuristic == "stale_lambda" for r in recs)

    def test_skips_active_function(self) -> None:
        metrics = [_metric("Lambda", "fn-01", "Invocations", unit="Count", avg=100.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "stale_lambda" for r in recs)

    def test_at_threshold_not_flagged(self) -> None:
        metrics = [_metric("Lambda", "fn-01", "Invocations", unit="Count", avg=1.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "stale_lambda" for r in recs)

    def test_zero_invocations_flagged_as_stale_not_high_error(self) -> None:
        # high_lambda_errors skips when invocations.avg == 0 (div-by-zero guard);
        # stale_lambda should still fire (0.0 < threshold).
        metrics = [
            _metric("Lambda", "fn-01", "Invocations", unit="Count", avg=0.0),
            _metric("Lambda", "fn-01", "Errors", unit="Count", avg=5.0),
        ]
        recs = _run(metrics=metrics, service_costs={"Lambda": 50.0})
        assert any(r.heuristic == "stale_lambda" for r in recs)
        assert not any(r.heuristic == "high_lambda_errors" for r in recs)


# ---------------------------------------------------------------------------
# _check_unattached_ebs
# ---------------------------------------------------------------------------

class TestCheckUnattachedEbs:
    def test_flags_unattached_volume(self) -> None:
        volumes = [{"VolumeId": "vol-001", "VolumeType": "gp2", "Size": 100, "Tags": []}]
        recs = _run(volumes=volumes)
        ebs = [r for r in recs if r.heuristic == "unattached_ebs"]
        assert len(ebs) == 1
        assert ebs[0].resource_id == "vol-001"
        # gp2 = $0.10/GiB × 100 GiB = $10/month
        assert ebs[0].estimated_savings == pytest.approx(10.0)

    def test_volume_type_affects_cost(self) -> None:
        volumes = [{"VolumeId": "vol-002", "VolumeType": "io1", "Size": 100, "Tags": []}]
        recs = _run(volumes=volumes)
        ebs = [r for r in recs if r.heuristic == "unattached_ebs"]
        # io1 = $0.125/GiB × 100 = $12.50
        assert ebs[0].estimated_savings == pytest.approx(12.5)

    @pytest.mark.parametrize(
        ("volume_type", "prices", "expected"),
        [
            ("io2", None, 12.5),             # default list price $0.125
            ("sc1", None, 1.5),              # default list price $0.015
            ("gp3", {"gp3": 0.0952}, 9.52),  # the user's regional price wins
        ],
    )
    def test_volume_is_priced_from_the_price_table(self, volume_type, prices, expected) -> None:
        volume = {"VolumeId": "vol-001", "VolumeType": volume_type, "Size": 100}
        found = analyze_recommendations(
            metrics=[], service_costs={}, unattached_volumes=[volume], rightsizing=[],
            volume_prices=prices,
        )
        assert found[0].estimated_savings == pytest.approx(expected)

    def test_name_tag_used_as_resource_name(self) -> None:
        volumes = [{
            "VolumeId": "vol-001",
            "VolumeType": "gp2",
            "Size": 10,
            "Tags": [{"Key": "Name", "Value": "my-data-vol"}],
        }]
        recs = _run(volumes=volumes)
        assert recs[0].resource_name == "my-data-vol"

    def test_no_name_tag_resource_name_is_none(self) -> None:
        volumes = [{"VolumeId": "vol-001", "VolumeType": "gp2", "Size": 10, "Tags": []}]
        recs = _run(volumes=volumes)
        assert recs[0].resource_name is None

    def test_multiple_volumes_all_flagged(self) -> None:
        volumes = [
            {"VolumeId": "vol-001", "VolumeType": "gp3", "Size": 50, "Tags": []},
            {"VolumeId": "vol-002", "VolumeType": "gp2", "Size": 200, "Tags": []},
        ]
        recs = _run(volumes=volumes)
        ebs = [r for r in recs if r.heuristic == "unattached_ebs"]
        assert len(ebs) == 2

    def test_high_savings_severity(self) -> None:
        # io1, 5000 GiB = $625/month → HIGH
        volumes = [{"VolumeId": "vol-big", "VolumeType": "io1", "Size": 5000, "Tags": []}]
        recs = _run(volumes=volumes)
        assert recs[0].severity == Severity.HIGH


# ---------------------------------------------------------------------------
# _check_low_throughput_ebs
# ---------------------------------------------------------------------------

class TestCheckLowThroughputEbs:
    def test_flags_low_throughput_volume(self) -> None:
        metrics = [_metric("EBS", "vol-001", "VolumeThroughputPercentage", avg=3.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 200.0})
        assert any(r.heuristic == "low_throughput_ebs" for r in recs)

    @pytest.mark.parametrize(
        ("service_costs", "expected"),
        [
            ({"EC2": 200.0}, 0.0),  # instance spend is not volume spend: savings unknown
            ({"EC2": 200.0, "EBS": 30.0}, 30.0),
        ],
    )
    def test_savings_come_from_volume_spend_only(self, service_costs, expected) -> None:
        metrics = [_metric("EBS", "vol-001", "VolumeThroughputPercentage", avg=3.0)]
        found = _run(metrics=metrics, service_costs=service_costs)
        assert [r.estimated_savings for r in found] == [expected]

    def test_skips_adequate_throughput(self) -> None:
        metrics = [_metric("EBS", "vol-001", "VolumeThroughputPercentage", avg=50.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "low_throughput_ebs" for r in recs)


# ---------------------------------------------------------------------------
# _check_underutilized_eks
# ---------------------------------------------------------------------------

class TestCheckUnderutilizedEks:
    def test_flags_when_both_cpu_and_memory_low(self) -> None:
        metrics = [
            _metric("EKS", "my-cluster", "node_cpu_utilization", avg=2.0),
            _metric("EKS", "my-cluster", "node_memory_utilization", avg=3.0),
        ]
        recs = _run(metrics=metrics, service_costs={"EKS": 500.0})
        assert any(r.heuristic == "underutilized_eks" for r in recs)

    def test_skips_when_memory_high(self) -> None:
        metrics = [
            _metric("EKS", "my-cluster", "node_cpu_utilization", avg=2.0),
            _metric("EKS", "my-cluster", "node_memory_utilization", avg=70.0),
        ]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "underutilized_eks" for r in recs)

    def test_skips_when_missing_memory_metric(self) -> None:
        metrics = [_metric("EKS", "my-cluster", "node_cpu_utilization", avg=2.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "underutilized_eks" for r in recs)


# ---------------------------------------------------------------------------
# _check_large_s3
# ---------------------------------------------------------------------------

class TestCheckLargeS3:
    def test_flags_large_bucket(self) -> None:
        # large_bucket_gb=1.0 → threshold = 1 GiB = 1073741824 bytes
        gib = 1024 ** 3
        metrics = [_metric("S3", "my-bucket", "BucketSizeBytes", unit="Bytes", avg=2 * gib)]
        recs = _run(metrics=metrics, service_costs={"S3": 100.0})
        assert any(r.heuristic == "large_s3" for r in recs)

    def test_skips_small_bucket(self) -> None:
        gib = 1024 ** 3
        metrics = [_metric("S3", "my-bucket", "BucketSizeBytes", unit="Bytes", avg=0.5 * gib)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "large_s3" for r in recs)


# ---------------------------------------------------------------------------
# _check_idle_alb
# ---------------------------------------------------------------------------

class TestCheckIdleAlb:
    def test_flags_idle_alb(self) -> None:
        metrics = [_metric("ALB", "arn:aws:alb/app/my-alb", "RequestCount", unit="Count", avg=0.0)]
        recs = _run(metrics=metrics, service_costs={"ALB": 50.0})
        assert any(r.heuristic == "idle_alb" for r in recs)

    def test_skips_active_alb(self) -> None:
        metrics = [_metric("ALB", "arn:aws:alb/app/my-alb", "RequestCount", unit="Count", avg=100.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "idle_alb" for r in recs)

    def test_at_threshold_not_flagged(self) -> None:
        # avg == 1.0 → not flagged (strictly less-than)
        metrics = [_metric("ALB", "arn:aws:alb/app/my-alb", "RequestCount", unit="Count", avg=1.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "idle_alb" for r in recs)


# ---------------------------------------------------------------------------
# _check_high_nat_transfer
# ---------------------------------------------------------------------------

class TestCheckHighNatTransfer:
    def test_flags_high_transfer(self) -> None:
        # high_nat_bytes_gb=1.0 → 1 GiB = 1073741824 bytes
        gib = 1024 ** 3
        metrics = [_metric("NAT Gateway", "nat-001", "BytesInFromSource", unit="Bytes", avg=2 * gib)]
        recs = _run(metrics=metrics, service_costs={"NAT Gateway": 200.0})
        assert any(r.heuristic == "high_nat_transfer" for r in recs)

    def test_skips_low_transfer(self) -> None:
        metrics = [_metric("NAT Gateway", "nat-001", "BytesInFromSource", unit="Bytes", avg=100.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "high_nat_transfer" for r in recs)


# ---------------------------------------------------------------------------
# _check_high_cloudfront_errors
# ---------------------------------------------------------------------------

class TestCheckHighCloudfrontErrors:
    def test_flags_high_error_rate(self) -> None:
        metrics = [_metric("CloudFront", "dist-01", "TotalErrorRate", avg=10.0)]
        recs = _run(metrics=metrics, service_costs={"CloudFront": 100.0})
        assert any(r.heuristic == "high_cloudfront_errors" for r in recs)

    def test_skips_low_error_rate(self) -> None:
        metrics = [_metric("CloudFront", "dist-01", "TotalErrorRate", avg=2.0)]
        recs = _run(metrics=metrics)
        assert not any(r.heuristic == "high_cloudfront_errors" for r in recs)


# ---------------------------------------------------------------------------
# classify_recommendation_severity
# ---------------------------------------------------------------------------

class TestClassifyRecommendationSeverity:
    def test_below_medium_is_low(self) -> None:
        recs = _run(
            volumes=[{"VolumeId": "vol-001", "VolumeType": "gp2", "Size": 1, "Tags": []}],
            thresholds=DEFAULT,
        )
        # 1 GiB × $0.10 = $0.10 → LOW
        assert recs[0].severity == Severity.LOW

    def test_medium_threshold(self) -> None:
        # 1000 GiB gp2 = $100 → exactly MEDIUM
        volumes = [{"VolumeId": "vol-001", "VolumeType": "gp2", "Size": 1000, "Tags": []}]
        recs = _run(volumes=volumes)
        assert recs[0].severity == Severity.MEDIUM

    def test_high_threshold(self) -> None:
        # 5000 GiB gp2 = $500 → exactly HIGH
        volumes = [{"VolumeId": "vol-001", "VolumeType": "gp2", "Size": 5000, "Tags": []}]
        recs = _run(volumes=volumes)
        assert recs[0].severity == Severity.HIGH


# ---------------------------------------------------------------------------
# _check_underutilized_ris
# ---------------------------------------------------------------------------

class TestCheckUnderutilizedRIs:
    def _ri(self, service: str = "Amazon Elastic Compute Cloud - Compute", util_pct: float = 70.0,
            unrealized: float = 200.0, purchased_hours: float = 1000.0) -> dict:
        return {
            "service": service,
            "utilization_pct": util_pct,
            "unrealized_savings": unrealized,
            "purchased_hours": purchased_hours,
        }

    def test_flags_underutilized_ri(self) -> None:
        recs = _run(ri_utilization=[self._ri(util_pct=70.0)])
        assert any(r.heuristic == "underutilized_ri" for r in recs)

    def test_at_threshold_not_flagged(self) -> None:
        # 80.0 == threshold → not flagged (strictly less-than)
        recs = _run(ri_utilization=[self._ri(util_pct=80.0)])
        assert not any(r.heuristic == "underutilized_ri" for r in recs)

    def test_above_threshold_not_flagged(self) -> None:
        recs = _run(ri_utilization=[self._ri(util_pct=95.0)])
        assert not any(r.heuristic == "underutilized_ri" for r in recs)

    def test_savings_from_unrealized_field(self) -> None:
        recs = _run(ri_utilization=[self._ri(util_pct=50.0, unrealized=300.0)])
        found = [r for r in recs if r.heuristic == "underutilized_ri"]
        assert found[0].estimated_savings == pytest.approx(300.0)

    def test_display_name_mapped(self) -> None:
        recs = _run(ri_utilization=[self._ri(service="Amazon Relational Database Service", util_pct=60.0)])
        found = [r for r in recs if r.heuristic == "underutilized_ri"]
        assert found[0].service == "RDS"
        assert "RDS" in found[0].title

    def test_unknown_service_uses_raw_name(self) -> None:
        recs = _run(ri_utilization=[self._ri(service="Amazon Foo", util_pct=60.0)])
        found = [r for r in recs if r.heuristic == "underutilized_ri"]
        assert found[0].service == "Amazon Foo"

    def test_multiple_services_flagged_independently(self) -> None:
        ris = [
            self._ri(service="Amazon Elastic Compute Cloud - Compute", util_pct=70.0),
            self._ri(service="Amazon Relational Database Service", util_pct=75.0),
        ]
        recs = _run(ri_utilization=ris)
        found = [r for r in recs if r.heuristic == "underutilized_ri"]
        assert len(found) == 2

    def test_empty_input_returns_no_recs(self) -> None:
        assert _run(ri_utilization=[]) == []

    def test_custom_threshold_respected(self) -> None:
        thresholds = RecommendationThresholds(**{**DEFAULT.__dict__, "ri_utilization_threshold_pct": 90.0})
        # 85% < 90% → flagged
        recs = _run(ri_utilization=[self._ri(util_pct=85.0)], thresholds=thresholds)
        assert any(r.heuristic == "underutilized_ri" for r in recs)


# ---------------------------------------------------------------------------
# _check_underutilized_sps
# ---------------------------------------------------------------------------

class TestCheckUnderutilizedSPs:
    def _sp(self, util_pct: float = 65.0, unused: float = 350.0,
            total: float = 1000.0) -> dict:
        return {
            "utilization_pct": util_pct,
            "unused_commitment": unused,
            "total_commitment": total,
        }

    def test_flags_underutilized_sp(self) -> None:
        recs = _run(sp_utilization=[self._sp(util_pct=65.0)])
        assert any(r.heuristic == "underutilized_sp" for r in recs)

    def test_at_threshold_not_flagged(self) -> None:
        recs = _run(sp_utilization=[self._sp(util_pct=80.0)])
        assert not any(r.heuristic == "underutilized_sp" for r in recs)

    def test_savings_from_unused_commitment(self) -> None:
        recs = _run(sp_utilization=[self._sp(util_pct=50.0, unused=400.0)])
        found = [r for r in recs if r.heuristic == "underutilized_sp"]
        assert found[0].estimated_savings == pytest.approx(400.0)

    def test_resource_id_is_savings_plans(self) -> None:
        recs = _run(sp_utilization=[self._sp()])
        found = [r for r in recs if r.heuristic == "underutilized_sp"]
        assert found[0].resource_id == "savings-plans"

    def test_empty_input_returns_no_recs(self) -> None:
        assert _run(sp_utilization=[]) == []


# ---------------------------------------------------------------------------
# _check_ri_purchase_opportunity
# ---------------------------------------------------------------------------

class TestCheckRIPurchaseOpportunity:
    def _ri_rec(self, service: str = "Amazon Elastic Compute Cloud - Compute", savings: float = 500.0,
                count: int = 3) -> dict:
        return {
            "service": service,
            "estimated_monthly_savings": savings,
            "recommendation_count": count,
        }

    def test_flags_purchase_opportunity(self) -> None:
        recs = _run(ri_purchase_recs=[self._ri_rec(savings=500.0)])
        assert any(r.heuristic == "ri_purchase_opportunity" for r in recs)

    def test_zero_savings_skipped(self) -> None:
        recs = _run(ri_purchase_recs=[self._ri_rec(savings=0.0)])
        assert not any(r.heuristic == "ri_purchase_opportunity" for r in recs)

    def test_savings_passed_through(self) -> None:
        recs = _run(ri_purchase_recs=[self._ri_rec(savings=750.0)])
        found = [r for r in recs if r.heuristic == "ri_purchase_opportunity"]
        assert found[0].estimated_savings == pytest.approx(750.0)

    def test_display_name_in_title(self) -> None:
        recs = _run(ri_purchase_recs=[self._ri_rec(service="Amazon Relational Database Service", savings=300.0)])
        found = [r for r in recs if r.heuristic == "ri_purchase_opportunity"]
        assert "RDS" in found[0].title

    def test_recommendation_count_in_detail(self) -> None:
        recs = _run(ri_purchase_recs=[self._ri_rec(savings=200.0, count=5)])
        found = [r for r in recs if r.heuristic == "ri_purchase_opportunity"]
        assert "5" in found[0].detail

    def test_multiple_services(self) -> None:
        recs = _run(ri_purchase_recs=[
            self._ri_rec(service="Amazon Elastic Compute Cloud - Compute", savings=600.0),
            self._ri_rec(service="Amazon Relational Database Service", savings=200.0),
        ])
        found = [r for r in recs if r.heuristic == "ri_purchase_opportunity"]
        assert len(found) == 2

    def test_empty_input_returns_no_recs(self) -> None:
        assert _run(ri_purchase_recs=[]) == []


# ---------------------------------------------------------------------------
# _check_sp_purchase_opportunity
# ---------------------------------------------------------------------------

class TestCheckSPPurchaseOpportunity:
    def _sp_rec(self, sp_type: str = "COMPUTE_SP", savings: float = 400.0,
                hourly: float = 1.5) -> dict:
        return {
            "sp_type": sp_type,
            "estimated_monthly_savings": savings,
            "hourly_commitment": hourly,
        }

    def test_flags_purchase_opportunity(self) -> None:
        recs = _run(sp_purchase_recs=[self._sp_rec(savings=400.0)])
        assert any(r.heuristic == "sp_purchase_opportunity" for r in recs)

    def test_zero_savings_skipped(self) -> None:
        recs = _run(sp_purchase_recs=[self._sp_rec(savings=0.0)])
        assert not any(r.heuristic == "sp_purchase_opportunity" for r in recs)

    def test_savings_passed_through(self) -> None:
        recs = _run(sp_purchase_recs=[self._sp_rec(savings=600.0)])
        found = [r for r in recs if r.heuristic == "sp_purchase_opportunity"]
        assert found[0].estimated_savings == pytest.approx(600.0)

    def test_display_name_in_title(self) -> None:
        recs = _run(sp_purchase_recs=[self._sp_rec(sp_type="EC2_INSTANCE_SP", savings=300.0)])
        found = [r for r in recs if r.heuristic == "sp_purchase_opportunity"]
        assert "EC2 Instance Savings Plan" in found[0].title

    def test_hourly_commitment_in_detail(self) -> None:
        recs = _run(sp_purchase_recs=[self._sp_rec(savings=300.0, hourly=2.0)])
        found = [r for r in recs if r.heuristic == "sp_purchase_opportunity"]
        assert "2.00" in found[0].detail

    def test_unknown_sp_type_uses_raw(self) -> None:
        recs = _run(sp_purchase_recs=[self._sp_rec(sp_type="UNKNOWN_SP", savings=200.0)])
        found = [r for r in recs if r.heuristic == "sp_purchase_opportunity"]
        assert "UNKNOWN_SP" in found[0].title

    def test_empty_input_returns_no_recs(self) -> None:
        assert _run(sp_purchase_recs=[]) == []


# ---------------------------------------------------------------------------
# All commitment checks together — sorting and integration
# ---------------------------------------------------------------------------

class TestCommitmentChecksIntegration:
    def test_commitment_recs_sorted_with_others(self) -> None:
        # SP purchase opportunity with high savings should sort above low-savings EC2 check
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=2.0)]
        sp_recs = [{"sp_type": "COMPUTE_SP", "estimated_monthly_savings": 2000.0, "hourly_commitment": 5.0}]
        recs = _run(metrics=metrics, service_costs={"EC2": 100.0}, sp_purchase_recs=sp_recs)
        assert recs[0].heuristic == "sp_purchase_opportunity"
        assert recs[0].estimated_savings == pytest.approx(2000.0)

    def test_no_commitment_data_still_runs_other_checks(self) -> None:
        # Passing no commitment data should not break other checks
        metrics = [_metric("EC2", "i-001", "CPUUtilization", avg=2.0)]
        recs = _run(metrics=metrics, service_costs={"EC2": 100.0})
        assert any(r.heuristic == "idle_ec2" for r in recs)
        assert not any(r.heuristic in (
            "underutilized_ri", "underutilized_sp",
            "ri_purchase_opportunity", "sp_purchase_opportunity",
        ) for r in recs)
