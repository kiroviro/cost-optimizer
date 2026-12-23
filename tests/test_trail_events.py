"""Unit tests for CloudTrailCollector — boto3 client is mocked, no AWS calls."""
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from aws_cost_optimizer.collectors.cloudtrail import CloudTrailCollector
from tests.helpers import client_error

START, END = date(2026, 2, 1), date(2026, 2, 8)
EC2 = "Amazon Elastic Compute Cloud - Compute"


def _event(name: str, hour: int = 12) -> dict:
    return {
        "EventName": name,
        "EventTime": datetime(2026, 2, 3, hour, tzinfo=timezone.utc),
        "Username": "deployer",
        "Resources": [{"ResourceName": "i-001", "ResourceType": "AWS::EC2::Instance"}],
    }


@pytest.fixture
def mock_client():
    with patch("boto3.client") as mock_boto3:
        client = MagicMock()
        mock_boto3.return_value = client
        yield client


class TestServiceMapping:
    @pytest.mark.parametrize(
        ("ce_service", "event_source", "event_name"),
        [
            ("Amazon Elastic Compute Cloud - Compute", "ec2.amazonaws.com", "RunInstances"),
            ("EC2 - Other", "ec2.amazonaws.com", "CreateNatGateway"),
            ("Amazon Elastic Container Service for Kubernetes", "eks.amazonaws.com", "CreateCluster"),
            ("Amazon Elastic Kubernetes Service", "eks.amazonaws.com", "CreateCluster"),
            ("Amazon Relational Database Service", "rds.amazonaws.com", "CreateDBInstance"),
        ],
    )
    def test_cost_explorer_name_selects_event_source(
        self, mock_client, ce_service, event_source, event_name
    ):
        mock_client.lookup_events.return_value = {"Events": [_event(event_name)]}

        events = CloudTrailCollector().get_cost_events(ce_service, START, END)

        attrs = mock_client.lookup_events.call_args[1]["LookupAttributes"]
        assert attrs == [{"AttributeKey": "EventSource", "AttributeValue": event_source}]
        assert [e.event_name for e in events] == [event_name]

    def test_unmapped_service_makes_no_call(self, mock_client):
        assert CloudTrailCollector().get_cost_events("Tax", START, END) == []
        mock_client.lookup_events.assert_not_called()


class TestLookupFailures:
    @pytest.fixture(autouse=True)
    def no_backoff_wait(self, monkeypatch):
        monkeypatch.setattr("tenacity.nap.time.sleep", lambda seconds: None)

    def test_throttled_page_is_retried(self, mock_client):
        mock_client.lookup_events.side_effect = [
            client_error("ThrottlingException"),
            {"Events": [_event("RunInstances")]},
        ]
        collector = CloudTrailCollector()

        events = collector.get_cost_events(EC2, START, END)

        assert [e.event_name for e in events] == ["RunInstances"]
        assert collector.warnings == []

    @pytest.mark.parametrize(
        ("responses", "collected"),
        [
            ([client_error("AccessDeniedException")], 0),
            # First page arrives, the second stays throttled through every attempt.
            ([{"Events": [_event("RunInstances")], "NextToken": "t"}]
             + [client_error("ThrottlingException")] * 3, 1),
        ],
    )
    def test_failed_lookup_keeps_partial_result_and_warns(
        self, mock_client, responses, collected
    ):
        mock_client.lookup_events.side_effect = responses
        collector = CloudTrailCollector()

        events = collector.get_cost_events(EC2, START, END)

        assert len(events) == collected
        assert len(collector.warnings) == 1
        assert EC2 in collector.warnings[0]
        assert responses[-1].response["Error"]["Code"] in collector.warnings[0]
