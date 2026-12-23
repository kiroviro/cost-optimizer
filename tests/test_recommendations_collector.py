"""Unit tests for RecommendationsCollector — boto3 clients are mocked, no AWS calls."""
from unittest.mock import MagicMock, patch

import pytest

from aws_cost_optimizer.collectors.recommendations import RecommendationsCollector
from tests.helpers import client_error

EC2 = "Amazon Elastic Compute Cloud - Compute"
RDS = "Amazon Relational Database Service"


@pytest.fixture
def ce():
    """The mocked Cost Explorer client (the EC2 client is a separate mock)."""
    clients = {"ce": MagicMock(), "ec2": MagicMock()}
    with patch("boto3.client", side_effect=lambda name, **_: clients[name]):
        yield clients["ce"]


def _utilization(pct: str, unrealized: str, hours: str) -> dict:
    return {
        "Total": {
            "UtilizationPercentage": pct,
            "UnrealizedSavings": unrealized,
            "PurchasedHours": hours,
        },
        "UtilizationsByTime": [],
    }


class TestRiUtilization:
    def test_queries_each_service_by_filter_not_group_by(self, ce):
        ce.get_reservation_utilization.return_value = _utilization("0", "0", "0")

        RecommendationsCollector().get_ri_utilization("2026-02-01", "2026-03-01")

        calls = [c[1] for c in ce.get_reservation_utilization.call_args_list]
        assert all("GroupBy" not in kwargs for kwargs in calls)
        services = [kwargs["Filter"]["Dimensions"]["Values"] for kwargs in calls]
        assert [EC2] in services and [RDS] in services
        assert all(kwargs["Filter"]["Dimensions"]["Key"] == "SERVICE" for kwargs in calls)

    def test_returns_totals_only_for_services_with_reservations(self, ce):
        def respond(**kwargs):
            service = kwargs["Filter"]["Dimensions"]["Values"][0]
            if service == RDS:
                return _utilization("62.5", "140.0", "720")
            return _utilization("0", "0", "0")

        ce.get_reservation_utilization.side_effect = respond

        result = RecommendationsCollector().get_ri_utilization("2026-02-01", "2026-03-01")

        assert result == [{
            "service": RDS,
            "utilization_pct": 62.5,
            "unrealized_savings": 140.0,
            "purchased_hours": 720.0,
        }]


class TestRiPurchaseRecommendations:
    def test_uses_cost_explorer_service_names(self, ce):
        ce.get_reservation_purchase_recommendation.return_value = {"Recommendations": []}

        RecommendationsCollector().get_ri_purchase_recommendations()

        asked = [c[1]["Service"] for c in ce.get_reservation_purchase_recommendation.call_args_list]
        assert EC2 in asked and RDS in asked
        assert "Amazon EC2" not in asked and "Amazon RDS" not in asked


# (collector method, arguments, boto3 client method it calls)
CE_SOURCES = [
    ("get_rightsizing_recommendations", (), "get_rightsizing_recommendation"),
    ("get_ri_utilization", ("2026-02-01", "2026-03-01"), "get_reservation_utilization"),
    ("get_sp_utilization", ("2026-02-01", "2026-03-01"), "get_savings_plans_utilization"),
    ("get_ri_purchase_recommendations", (), "get_reservation_purchase_recommendation"),
    ("get_sp_purchase_recommendations", (), "get_savings_plans_purchase_recommendation"),
]


class TestFailedSources:
    @pytest.mark.parametrize(("method", "args", "api_call"), CE_SOURCES)
    def test_failed_source_is_recorded_not_raised(self, ce, method, args, api_call):
        getattr(ce, api_call).side_effect = client_error("AccessDeniedException")
        collector = RecommendationsCollector()

        assert getattr(collector, method)(*args) == []
        assert collector.warnings
        assert all("AccessDeniedException" in line for line in collector.warnings)

    @pytest.mark.parametrize(("method", "args", "api_call"), CE_SOURCES)
    def test_account_without_such_data_is_not_a_failure(self, ce, method, args, api_call):
        getattr(ce, api_call).side_effect = client_error("DataUnavailableException")
        collector = RecommendationsCollector()

        assert getattr(collector, method)(*args) == []
        assert collector.warnings == []

class TestUnattachedVolumes:
    def test_reads_every_region_and_records_the_one_that_fails(self):
        readable, refused = MagicMock(), MagicMock()
        readable.get_paginator.return_value.paginate.return_value = [
            {"Volumes": [{"VolumeId": "vol-1", "Size": 100}]}
        ]
        refused.get_paginator.side_effect = client_error("UnauthorizedOperation")
        by_region = {"eu-central-1": readable, "us-west-2": refused}

        def client(name, region_name):
            return by_region[region_name] if name == "ec2" else MagicMock()

        with patch("boto3.client", side_effect=client):
            collector = RecommendationsCollector(["eu-central-1", "us-west-2"])
            volumes = collector.get_unattached_volumes()

        assert volumes == [{"VolumeId": "vol-1", "Size": 100, "Region": "eu-central-1"}]
        assert len(collector.warnings) == 1
        assert "us-west-2" in collector.warnings[0]
        assert "UnauthorizedOperation" in collector.warnings[0]
