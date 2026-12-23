"""Unit tests for CloudWatchCollector — all boto3 calls are mocked."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from aws_cost_optimizer.collectors.cloudwatch import (
    CloudWatchCollector,
    _aggregate_fleet,
    collect_metrics,
    parse_window,
)
from aws_cost_optimizer.models import MetricSummary
from tests.helpers import client_error


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_summary(
    service: str = "EC2",
    metric_name: str = "CPUUtilization",
    unit: str = "Percent",
    avg: float = 50.0,
    max: float = 80.0,
    min: float = 20.0,
    resource_id: str | None = "i-001",
    resource_name: str | None = "web-01",
) -> MetricSummary:
    return MetricSummary(
        service=service,
        metric_name=metric_name,
        unit=unit,
        avg=avg,
        max=max,
        min=min,
        resource_id=resource_id,
        resource_name=resource_name,
    )


def _metric_response(
    results: list[dict], next_token: str | None = None
) -> dict:
    resp: dict = {"MetricDataResults": results}
    if next_token:
        resp["NextToken"] = next_token
    return resp


def _metric_result(qid: str, values: list[float]) -> dict:
    return {
        "Id": qid,
        "Label": "test",
        "Timestamps": [datetime.now(tz=timezone.utc)] * len(values),
        "Values": values,
        "StatusCode": "Complete",
    }


def _make_paginator(pages: list[dict]) -> MagicMock:
    pag = MagicMock()
    pag.paginate.return_value = iter(pages)
    return pag


@pytest.fixture
def mock_clients():
    """Patch boto3.client and return per-service MagicMocks."""
    clients = {
        "cloudwatch": MagicMock(),
        "ec2": MagicMock(),
        "rds": MagicMock(),
        "lambda": MagicMock(),
        "elbv2": MagicMock(),
        "eks": MagicMock(),
        "s3": MagicMock(),
        "cloudfront": MagicMock(),
    }
    with patch("boto3.client") as mock_boto3:
        mock_boto3.side_effect = lambda service, **kw: clients[service]
        yield clients


# ---------------------------------------------------------------------------
# parse_window
# ---------------------------------------------------------------------------

class TestParseWindow:
    @pytest.mark.parametrize("window,days", [
        ("1d", 1), ("3d", 3), ("7d", 7), ("2w", 14), ("1m", 30), ("1q", 90),
    ])
    def test_lookback_days(self, window: str, days: int) -> None:
        start, end, _ = parse_window(window)
        actual_days = (end - start).days
        assert actual_days == days

    @pytest.mark.parametrize("window,period", [
        ("1d", 300), ("3d", 900), ("7d", 3600), ("2w", 3600), ("1m", 14400), ("1q", 86400),
    ])
    def test_period_seconds(self, window: str, period: int) -> None:
        _, _, actual_period = parse_window(window)
        assert actual_period == period

    def test_invalid_window_raises(self) -> None:
        with pytest.raises(ValueError, match="Invalid window"):
            parse_window("5d")

    def test_end_is_approximately_now(self) -> None:
        _, end, _ = parse_window("7d")
        delta = (datetime.now(tz=timezone.utc) - end).total_seconds()
        assert abs(delta) < 5  # within 5 seconds


# ---------------------------------------------------------------------------
# _aggregate_fleet
# ---------------------------------------------------------------------------

class TestAggregateFleet:
    def test_averages_avg_across_resources(self) -> None:
        summaries = [
            _make_summary(avg=20.0, max=30.0, min=10.0, resource_id="i-001"),
            _make_summary(avg=40.0, max=60.0, min=20.0, resource_id="i-002"),
        ]
        fleet = _aggregate_fleet(summaries)
        assert len(fleet) == 1
        assert fleet[0].avg == pytest.approx(30.0)
        assert fleet[0].max == pytest.approx(60.0)
        assert fleet[0].min == pytest.approx(10.0)

    def test_fleet_has_no_resource_id(self) -> None:
        summaries = [_make_summary(resource_id="i-001")]
        fleet = _aggregate_fleet(summaries)
        assert fleet[0].resource_id is None
        assert fleet[0].resource_name is None

    def test_groups_by_metric_name(self) -> None:
        summaries = [
            _make_summary(metric_name="CPUUtilization", avg=50.0, resource_id="i-001"),
            _make_summary(metric_name="NetworkIn", unit="Bytes", avg=1000.0, resource_id="i-001"),
            _make_summary(metric_name="CPUUtilization", avg=70.0, resource_id="i-002"),
        ]
        fleet = _aggregate_fleet(summaries)
        by_metric = {s.metric_name: s for s in fleet}
        assert set(by_metric.keys()) == {"CPUUtilization", "NetworkIn"}
        assert by_metric["CPUUtilization"].avg == pytest.approx(60.0)

    def test_empty_input_returns_empty(self) -> None:
        assert _aggregate_fleet([]) == []

    def test_single_resource_fleet_equals_resource(self) -> None:
        summary = _make_summary(avg=75.0, max=90.0, min=60.0)
        fleet = _aggregate_fleet([summary])
        assert fleet[0].avg == pytest.approx(75.0)
        assert fleet[0].service == "EC2"


# ---------------------------------------------------------------------------
# CloudWatchCollector
# ---------------------------------------------------------------------------

class TestGetMetrics:
    def test_ec2_returns_per_instance_and_fleet(self, mock_clients: dict) -> None:
        ec2 = mock_clients["ec2"]
        cw = mock_clients["cloudwatch"]

        # Resource discovery: one running instance
        ec2.get_paginator.return_value = _make_paginator([{
            "Reservations": [{
                "Instances": [{
                    "InstanceId": "i-0abc",
                    "Tags": [{"Key": "Name", "Value": "web-01"}],
                }]
            }]
        }])

        # CloudWatch returns CPU data for the one query (q0m0=CPU, q0m1=NetworkIn, q0m2=NetworkOut)
        cw.get_metric_data.return_value = _metric_response([
            _metric_result("q0m0", [30.0, 50.0, 40.0]),  # CPUUtilization
            _metric_result("q0m1", [1_000_000.0, 2_000_000.0]),  # NetworkIn
            _metric_result("q0m2", [500_000.0]),  # NetworkOut
        ])

        collector = CloudWatchCollector()
        summaries = collector.get_metrics(["ec2"], "7d")

        # 3 per-resource + 3 fleet = 6
        assert len(summaries) == 6
        per_res = [s for s in summaries if s.resource_id is not None]
        fleet = [s for s in summaries if s.resource_id is None]
        assert len(per_res) == 3
        assert len(fleet) == 3

        cpu = next(s for s in per_res if s.metric_name == "CPUUtilization")
        assert cpu.resource_id == "i-0abc"
        assert cpu.resource_name == "web-01"
        assert cpu.avg == pytest.approx(40.0)
        assert cpu.max == pytest.approx(50.0)
        assert cpu.min == pytest.approx(30.0)

    def test_unknown_service_is_skipped(self, mock_clients: dict) -> None:
        collector = CloudWatchCollector()
        summaries = collector.get_metrics(["nonexistent"], "1d")
        assert summaries == []

    def test_empty_resources_skips_metric_fetch(self, mock_clients: dict) -> None:
        ec2 = mock_clients["ec2"]
        cw = mock_clients["cloudwatch"]
        # No running instances
        ec2.get_paginator.return_value = _make_paginator([{"Reservations": []}])

        collector = CloudWatchCollector()
        summaries = collector.get_metrics(["ec2"], "1d")

        assert summaries == []
        cw.get_metric_data.assert_not_called()

    def test_metric_data_pagination(self, mock_clients: dict) -> None:
        ec2 = mock_clients["ec2"]
        cw = mock_clients["cloudwatch"]

        ec2.get_paginator.return_value = _make_paginator([{
            "Reservations": [{"Instances": [{"InstanceId": "i-001", "Tags": []}]}]
        }])

        # Two pages of metric data
        cw.get_metric_data.side_effect = [
            _metric_response([_metric_result("q0m0", [10.0, 20.0])], next_token="page2"),
            _metric_response([_metric_result("q0m0", [30.0])]),
            # Remaining metrics return empty
            _metric_response([]),
        ]

        collector = CloudWatchCollector()
        summaries = collector.get_metrics(["ec2"], "7d")

        # CPUUtilization should aggregate all 3 values: avg=(10+20+30)/3=20
        cpu_per_resource = next(
            (s for s in summaries if s.resource_id == "i-001" and s.metric_name == "CPUUtilization"),
            None,
        )
        assert cpu_per_resource is not None
        assert cpu_per_resource.avg == pytest.approx(20.0)

    def test_no_data_for_metric_excluded_from_results(self, mock_clients: dict) -> None:
        ec2 = mock_clients["ec2"]
        cw = mock_clients["cloudwatch"]

        ec2.get_paginator.return_value = _make_paginator([{
            "Reservations": [{"Instances": [{"InstanceId": "i-001", "Tags": []}]}]
        }])
        # All values empty — no data points
        cw.get_metric_data.return_value = _metric_response([
            _metric_result("q0m0", []),
            _metric_result("q0m1", []),
            _metric_result("q0m2", []),
        ])

        collector = CloudWatchCollector()
        summaries = collector.get_metrics(["ec2"], "1d")
        assert summaries == []

    def test_lambda_resource_discovery(self, mock_clients: dict) -> None:
        lmb = mock_clients["lambda"]
        cw = mock_clients["cloudwatch"]

        lmb.get_paginator.return_value = _make_paginator([{
            "Functions": [{"FunctionName": "my-function"}]
        }])
        # Lambda has 3 metrics: q0m0=Invocations, q0m1=Duration, q0m2=Errors
        cw.get_metric_data.return_value = _metric_response([
            _metric_result("q0m0", [100.0]),   # Invocations
            _metric_result("q0m1", [250.0]),   # Duration
            _metric_result("q0m2", [2.0]),     # Errors
        ])

        collector = CloudWatchCollector()
        summaries = collector.get_metrics(["lambda"], "7d")

        per_res = [s for s in summaries if s.resource_id is not None]
        fleet = [s for s in summaries if s.resource_id is None]

        # 3 per-resource + 3 fleet = 6 total
        assert len(per_res) == 3
        assert len(fleet) == 3

        metric_names = {s.metric_name for s in per_res}
        assert metric_names == {"Invocations", "Duration", "Errors"}

        invocations = next(s for s in per_res if s.metric_name == "Invocations")
        assert invocations.resource_id == "my-function"
        assert invocations.avg == pytest.approx(100.0)

    def test_failed_service_is_recorded_and_the_rest_still_collected(
        self, mock_clients: dict
    ) -> None:
        mock_clients["rds"].get_paginator.side_effect = client_error("AccessDeniedException")
        mock_clients["lambda"].get_paginator.return_value = _make_paginator([{
            "Functions": [{"FunctionName": "my-function"}]
        }])
        mock_clients["cloudwatch"].get_metric_data.return_value = _metric_response([
            _metric_result("q0m0", [100.0]),
        ])

        collector = CloudWatchCollector()
        collected = collector.get_metrics(["rds", "lambda"], "7d")

        assert {metric.service for metric in collected} == {"Lambda"}
        assert len(collector.warnings) == 1
        assert "rds" in collector.warnings[0]
        assert "AccessDeniedException" in collector.warnings[0]


# ---------------------------------------------------------------------------
# collect_metrics — several regions
# ---------------------------------------------------------------------------

@pytest.fixture
def regional_clients():
    """Patch boto3.client with one MagicMock per (service, region)."""
    clients: dict[tuple[str, str], MagicMock] = {}

    def client(name, region_name):
        return clients.setdefault((name, region_name), MagicMock())

    with patch("boto3.client", side_effect=client):
        yield client


def _one_instance(client, region: str, instance_id: str, load: float) -> None:
    client("ec2", region).get_paginator.return_value = _make_paginator([{
        "Reservations": [{"Instances": [{"InstanceId": instance_id}]}]
    }])
    client("cloudwatch", region).get_metric_data.return_value = _metric_response([
        _metric_result("q0m0", [load]),
    ])


class TestCollectMetrics:
    def test_scans_every_region_and_aggregates_the_fleet_once(self, regional_clients):
        _one_instance(regional_clients, "eu-central-1", "i-a", load=20.0)
        _one_instance(regional_clients, "us-west-2", "i-b", load=40.0)

        metrics, warnings = collect_metrics(["eu-central-1", "us-west-2"], ["ec2"], "7d")

        per_resource = {m.resource_id: m.region for m in metrics if m.resource_id}
        assert per_resource == {"i-a": "eu-central-1", "i-b": "us-west-2"}
        fleet = [m for m in metrics if m.resource_id is None]
        assert [m.avg for m in fleet] == [pytest.approx(30.0)]
        assert warnings == []

    def test_region_that_fails_is_named_and_the_rest_still_collected(self, regional_clients):
        regional_clients("ec2", "eu-central-1").get_paginator.side_effect = client_error(
            "UnauthorizedOperation"
        )
        _one_instance(regional_clients, "us-west-2", "i-b", load=40.0)

        metrics, warnings = collect_metrics(["eu-central-1", "us-west-2"], ["ec2"], "7d")

        assert {m.resource_id for m in metrics if m.resource_id} == {"i-b"}
        assert len(warnings) == 1
        assert "eu-central-1" in warnings[0] and "UnauthorizedOperation" in warnings[0]

    def test_global_service_is_read_once_from_us_east_1(self, regional_clients):
        regional_clients("cloudfront", "us-east-1").list_distributions.return_value = {
            "DistributionList": {"Items": [{"Id": "E1"}]}
        }
        regional_clients("cloudwatch", "us-east-1").get_metric_data.return_value = (
            _metric_response([_metric_result("q0m0", [500.0])])
        )

        metrics, _ = collect_metrics(["eu-central-1", "eu-west-1"], ["cloudfront"], "7d")

        per_resource = [m for m in metrics if m.resource_id]
        assert [(m.resource_id, m.region) for m in per_resource] == [("E1", "global")]
