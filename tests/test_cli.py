"""CLI tests — every boto3 client is a mock, no AWS calls."""
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from aws_cost_optimizer import cli
from aws_cost_optimizer.config import Config
from tests.helpers import client_error, make_service

TODAY = date(2026, 3, 1)
SESSION_REGION = "eu-north-1"
EC2 = "Amazon Elastic Compute Cloud - Compute"
NO_ACCESS = "AccessDeniedException"


def _cost_and_usage(**request) -> dict:
    """Answer GetCostAndUsage: 300 USD of EC2 in windows ending today, nothing before.

    Every period comparison therefore sees a HIGH anomaly for EC2.
    """
    period = request["TimePeriod"]
    amount = "300.0" if period["End"] == TODAY.isoformat() else "0.0"
    cost = {"UnblendedCost": {"Amount": amount, "Unit": "USD"}}
    groups = [{"Keys": [EC2], "Metrics": cost}] if "GroupBy" in request else []
    return {"ResultsByTime": [{"TimePeriod": period, "Total": cost, "Groups": groups}]}


@pytest.fixture
def cloud(monkeypatch):
    """Mock every boto3 client: an account with EC2 spend and no resources.

    Returns the clients by service name; tests make single calls fail.
    """
    clients = {
        name: MagicMock()
        for name in ["ce", "cloudwatch", "ec2", "rds", "lambda", "elbv2", "eks", "s3",
                     "cloudfront", "cloudtrail"]
    }
    for name in ["ec2", "rds", "lambda", "elbv2"]:
        clients[name].get_paginator.return_value.paginate.return_value = []
    clients["eks"].list_clusters.return_value = {"clusters": []}
    clients["s3"].list_buckets.return_value = {"Buckets": []}
    clients["cloudfront"].list_distributions.return_value = {}
    clients["cloudtrail"].lookup_events.return_value = {"Events": []}
    ce = clients["ce"]
    ce.get_cost_and_usage.side_effect = _cost_and_usage
    ce.get_rightsizing_recommendation.return_value = {}
    ce.get_reservation_utilization.return_value = {}
    ce.get_savings_plans_utilization.return_value = {}
    ce.get_reservation_purchase_recommendation.return_value = {}
    ce.get_savings_plans_purchase_recommendation.return_value = {}

    monkeypatch.setattr(cli, "load_config", lambda path=None: Config())
    monkeypatch.setattr(cli, "_utc_today", lambda: TODAY)
    # The session region comes from here, never from the developer's own profile.
    monkeypatch.setenv("AWS_DEFAULT_REGION", SESSION_REGION)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/config")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with patch("boto3.client", side_effect=lambda name, **_: clients[name]) as factory:
        clients["factory"] = factory
        yield clients


def regions_used(cloud, service: str) -> set[str]:
    """Regions in which the CLI created a client for `service`."""
    calls = cloud["factory"].call_args_list
    return {call.kwargs["region_name"] for call in calls if call.args[0] == service}


def invoke(*args: str, env: dict | None = None):
    return CliRunner().invoke(cli.main, list(args), env=env)


class TestRegions:
    @pytest.mark.parametrize(
        ("command", "service"),
        [("metrics", "rds"), ("recommendations", "rds"), ("correlate", "cloudtrail")],
    )
    def test_region_option_selects_the_regions_scanned(self, cloud, command, service):
        result = invoke(
            command, "--region", "eu-central-1", "--region", "us-west-2", "--output", "json"
        )

        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["regions"] == ["eu-central-1", "us-west-2"]
        used = regions_used(cloud, service)
        # us-east-1 may appear too: the collector for global CloudFront lives there.
        assert {"eu-central-1", "us-west-2"} <= used and SESSION_REGION not in used

    def test_default_is_the_session_region(self, cloud):
        result = invoke("metrics", "--service", "rds", "--output", "json")

        assert json.loads(result.output)["regions"] == [SESSION_REGION]
        assert regions_used(cloud, "rds") == {SESSION_REGION}

    def test_all_scans_the_regions_enabled_for_the_account(self, cloud):
        cloud["ec2"].describe_regions.return_value = {
            "Regions": [{"RegionName": "sa-east-1"}, {"RegionName": "eu-central-1"}]
        }

        result = invoke("metrics", "--region", "all", "--output", "json")

        assert json.loads(result.output)["regions"] == ["eu-central-1", "sa-east-1"]

    def test_metrics_exits_non_zero_when_nothing_could_be_read(self, cloud):
        cloud["rds"].get_paginator.side_effect = client_error(NO_ACCESS)

        result = invoke("metrics", "--service", "rds", "--output", "json")

        assert result.exit_code == 1
        assert len(json.loads(result.output)["data_gaps"]) == 1

    def test_all_fails_clearly_when_regions_cannot_be_listed(self, cloud):
        cloud["ec2"].describe_regions.side_effect = client_error("UnauthorizedOperation")

        result = invoke("metrics", "--region", "all")

        assert result.exit_code != 0
        assert "UnauthorizedOperation" in result.output and "--region" in result.output

    def test_events_from_every_region_are_merged(self, cloud):
        cloud["cloudtrail"].lookup_events.return_value = {"Events": [{
            "EventName": "RunInstances",
            "EventTime": datetime(2026, 2, 25, 12, tzinfo=timezone.utc),
        }]}

        result = invoke(
            "correlate", "--mode", "wow", "--output", "json",
            "--region", "eu-central-1", "--region", "us-west-2",
        )

        events = json.loads(result.output)["correlations"][0]["events"]
        assert sorted(event["region"] for event in events) == ["eu-central-1", "us-west-2"]


class TestAnalyzeModel:
    def test_missing_model_points_to_the_model_list_instead_of_naming_models(self, cloud):
        result = invoke("analyze", env={"ANTHROPIC_API_KEY": "test-key"})

        assert result.exit_code != 0
        assert "https://platform.claude.com/docs/en/models/overview" in result.output
        assert "claude-" not in result.output  # a hard-coded list goes stale


class TestDataGaps:
    def test_recommendations_json_lists_failed_sources(self, cloud):
        cloud["rds"].get_paginator.side_effect = client_error(NO_ACCESS)
        cloud["ce"].get_savings_plans_utilization.side_effect = client_error(NO_ACCESS)

        result = invoke("recommendations", "--output", "json")

        assert result.exit_code == 0, result.output
        gaps = json.loads(result.output)["data_gaps"]
        assert len(gaps) == 2
        assert "rds" in gaps[0] and "Savings Plans" in gaps[1]
        assert all(NO_ACCESS in gap for gap in gaps)

    def test_recommendations_terminal_does_not_claim_all_clear(self, cloud):
        cloud["ce"].get_savings_plans_utilization.side_effect = client_error(NO_ACCESS)

        result = invoke("recommendations")

        assert "Incomplete data" in result.output
        assert NO_ACCESS in result.output
        assert "well-optimized" not in result.output

    def test_analyze_tells_the_user_and_the_model(self, cloud, monkeypatch):
        cloud["rds"].get_paginator.side_effect = client_error(NO_ACCESS)
        cloud["ec2"].get_paginator.side_effect = client_error("UnauthorizedOperation")
        sent = {}

        def record(system_prompt, user_prompt, model, api_key, max_tokens, data_gaps):
            sent.update(user_prompt=user_prompt, data_gaps=data_gaps)

        monkeypatch.setattr(cli, "render_analysis_json", record)

        result = invoke(
            "analyze", "--model", "test-model", "--output", "json",
            env={"ANTHROPIC_API_KEY": "test-key"},
        )

        assert result.exit_code == 0, result.output
        assert any("rds" in gap for gap in sent["data_gaps"])
        assert any("EBS volumes" in gap for gap in sent["data_gaps"])
        assert all(gap in sent["user_prompt"] for gap in sent["data_gaps"])

    def test_tags_json_names_the_tag_key_that_could_not_be_read(self, cloud, monkeypatch):
        monkeypatch.setattr(
            cli, "load_config", lambda path=None: Config(required_tags=["Team", "Owner"])
        )

        def refuse_owner(**request):
            if {"Type": "TAG", "Key": "Owner"} in request["GroupBy"]:
                raise client_error(NO_ACCESS)
            return _cost_and_usage(**request)

        cloud["ce"].get_cost_and_usage.side_effect = refuse_owner

        result = invoke("tags", "--output", "json")

        assert result.exit_code == 0, result.output
        document = json.loads(result.output)
        assert [coverage["tag_key"] for coverage in document["tag_coverage"]] == ["Team"]
        assert len(document["data_gaps"]) == 1
        assert "Owner" in document["data_gaps"][0] and NO_ACCESS in document["data_gaps"][0]

    def test_correlate_json_lists_failed_lookups(self, cloud):
        cloud["cloudtrail"].lookup_events.side_effect = client_error(NO_ACCESS)

        result = invoke("correlate", "--mode", "wow", "--output", "json")

        assert result.exit_code == 0, result.output
        gaps = json.loads(result.output)["data_gaps"]
        assert len(gaps) == 1
        assert EC2 in gaps[0] and NO_ACCESS in gaps[0]


class TestBuildServiceCosts:
    @pytest.mark.parametrize(
        ("ce_name", "key"),
        [
            ("Amazon Elastic Compute Cloud - Compute", "EC2"),
            ("Amazon Relational Database Service", "RDS"),
            ("AWS Lambda", "Lambda"),
            ("Amazon Elastic Load Balancing", "ALB"),
            ("Amazon Elastic Container Service for Kubernetes", "EKS"),
            ("Amazon Elastic Kubernetes Service", "EKS"),
            ("Amazon Simple Storage Service", "S3"),
            ("Amazon CloudFront", "CloudFront"),
        ],
    )
    def test_maps_cost_explorer_service_name(self, ce_name, key):
        costs = cli._build_service_costs([make_service(ce_name, 300.0)], {})
        assert costs == {key: 300.0}

    def test_unknown_service_is_ignored(self):
        assert cli._build_service_costs([make_service("Amazon EC2", 300.0)], {}) == {}

    @pytest.mark.parametrize("ce_name", [EC2, "Amazon Virtual Private Cloud"])
    def test_volumes_and_nat_gateways_do_not_borrow_another_pool(self, ce_name):
        costs = cli._build_service_costs([make_service(ce_name, 300.0)], {})
        assert "EBS" not in costs and "NAT Gateway" not in costs

    def test_volume_and_nat_spend_come_from_ec2_other_usage_types(self):
        usage = {
            "EUC1-EBS:VolumeUsage.gp3": 40.0,
            "EBS:VolumeP-IOPS.piops": 5.0,
            "EBS:SnapshotUsage": 9.0,  # snapshots are not volumes
            "USE1-NatGateway-Hours": 30.0,
            "NatGateway-Bytes": 2.0,
            "DataTransfer-Out-Bytes": 7.0,
        }
        costs = cli._build_service_costs([], usage)
        assert costs == {"EBS": 45.0, "NAT Gateway": 32.0}


class TestUtcToday:
    def test_uses_utc_date_at_local_day_boundary(self, monkeypatch):
        # 00:30 on 1 March in UTC+2 is still 28 February in UTC, the clock
        # Cost Explorer bills by.
        local_now = datetime(2026, 3, 1, 0, 30, tzinfo=timezone(timedelta(hours=2)))

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return local_now.astimezone(tz)

        monkeypatch.setattr(cli, "datetime", FrozenDatetime)
        assert cli._utc_today() == date(2026, 2, 28)


class RecordingCostCollector:
    """Stands in for CostExplorerCollector and records the requested windows."""

    def __init__(self):
        self.windows: list[tuple[date, date]] = []

    def get_service_costs(self, start, end, granularity="MONTHLY"):
        self.windows.append((start, end))
        return []


class TestAlertWindows:
    @pytest.mark.parametrize(
        ("mode", "expected"),
        [
            ("wow", [("2026-02-22", "2026-03-01"), ("2026-02-15", "2026-02-22")]),
            ("mom", [("2026-01-30", "2026-03-01"), ("2025-12-31", "2026-01-30")]),
            ("rolling", [("2026-02-22", "2026-03-01"), ("2026-02-15", "2026-02-22"),
                         ("2026-02-08", "2026-02-15")]),
        ],
    )
    def test_windows_end_at_last_full_day(self, mode, expected):
        collector = RecordingCostCollector()
        cli._compute_alert_trends(
            mode, date(2026, 3, 1), collector, cli.SeverityThresholds(), baseline_window_weeks=2
        )
        asked = [(s.isoformat(), e.isoformat()) for s, e in collector.windows]
        assert asked == expected
