"""The collectors retry transient AWS errors only."""
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from aws_cost_optimizer.collectors.cost_explorer import CostExplorerCollector
from aws_cost_optimizer.collectors.retry import is_transient
from tests.helpers import client_error


@pytest.fixture(autouse=True)
def no_backoff_wait(monkeypatch):
    monkeypatch.setattr("tenacity.nap.time.sleep", lambda seconds: None)


@pytest.fixture
def mock_client():
    with patch("boto3.client") as mock_boto3:
        client = MagicMock()
        mock_boto3.return_value = client
        yield client


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (client_error("ThrottlingException"), True),
        (client_error("LimitExceededException"), True),
        (client_error("InternalFailure"), True),
        (EndpointConnectionError(endpoint_url="https://ce.us-east-1.amazonaws.com"), True),
        (client_error("AccessDeniedException"), False),
        (client_error("ValidationException"), False),
        (KeyError("ResultsByTime"), False),
    ],
)
def test_is_transient(exc, expected):
    assert is_transient(exc) is expected


class TestCostExplorerRetry:
    def test_access_denied_is_not_retried(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = client_error("AccessDeniedException")

        with pytest.raises(ClientError):
            CostExplorerCollector().get_daily_costs(date(2026, 2, 1), date(2026, 2, 8))

        assert mock_client.get_cost_and_usage.call_count == 1

    def test_throttling_is_retried(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = [
            client_error("ThrottlingException"),
            {"ResultsByTime": []},
        ]

        assert CostExplorerCollector().get_daily_costs(date(2026, 2, 1), date(2026, 2, 8)) == []
        assert mock_client.get_cost_and_usage.call_count == 2
