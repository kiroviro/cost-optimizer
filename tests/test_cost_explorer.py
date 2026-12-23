"""Unit tests for CostExplorerCollector — boto3 client is mocked, no AWS calls."""
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from aws_cost_optimizer.cli import _date_range
from aws_cost_optimizer.collectors.cost_explorer import CostExplorerCollector


def _daily_response(days: list[tuple[str, str, float]], next_token: str | None = None) -> dict:
    response: dict = {
        "ResultsByTime": [
            {
                "TimePeriod": {"Start": start, "End": end},
                "Total": {"UnblendedCost": {"Amount": str(cost), "Unit": "USD"}},
                "Groups": [],
            }
            for start, end, cost in days
        ]
    }
    if next_token:
        response["NextPageToken"] = next_token
    return response


def _service_response(
    period_start: str,
    period_end: str,
    services: list[tuple[str, float]],
    next_token: str | None = None,
) -> dict:
    response: dict = {
        "ResultsByTime": [
            {
                "TimePeriod": {"Start": period_start, "End": period_end},
                "Total": {},
                "Groups": [
                    {
                        "Keys": [svc],
                        "Metrics": {"UnblendedCost": {"Amount": str(cost), "Unit": "USD"}},
                    }
                    for svc, cost in services
                ],
            }
        ]
    }
    if next_token:
        response["NextPageToken"] = next_token
    return response


@pytest.fixture
def mock_client():
    with patch("boto3.client") as mock_boto3:
        client = MagicMock()
        mock_boto3.return_value = client
        yield client


class TestGetDailyCosts:
    def test_returns_daily_costs(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _daily_response([
            ("2026-02-01", "2026-02-02", 100.0),
            ("2026-02-02", "2026-02-03", 200.0),
            ("2026-02-03", "2026-02-04", 150.0),
        ])
        results = CostExplorerCollector().get_daily_costs(date(2026, 2, 1), date(2026, 2, 4))

        assert len(results) == 3
        assert results[0].date == date(2026, 2, 1)
        assert results[0].total_cost == pytest.approx(100.0)
        assert results[0].currency == "USD"

    def test_paginates_until_no_next_token(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = [
            _daily_response([("2026-02-01", "2026-02-02", 100.0)], next_token="page2"),
            _daily_response([("2026-02-02", "2026-02-03", 200.0)]),
        ]
        results = CostExplorerCollector().get_daily_costs(date(2026, 2, 1), date(2026, 2, 3))

        assert len(results) == 2
        assert mock_client.get_cost_and_usage.call_count == 2
        second_call_kwargs = mock_client.get_cost_and_usage.call_args_list[1][1]
        assert second_call_kwargs["NextPageToken"] == "page2"

    def test_passes_correct_date_range(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _daily_response([])
        CostExplorerCollector().get_daily_costs(date(2026, 2, 1), date(2026, 3, 1))

        kwargs = mock_client.get_cost_and_usage.call_args[1]
        assert kwargs["TimePeriod"] == {"Start": "2026-02-01", "End": "2026-03-01"}
        assert kwargs["Granularity"] == "DAILY"

    def test_empty_response_returns_empty_list(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _daily_response([])
        assert CostExplorerCollector().get_daily_costs(date(2026, 2, 1), date(2026, 2, 2)) == []


class TestGetServiceCosts:
    def test_returns_service_costs(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01",
            [("Amazon EC2", 450.0), ("Amazon S3", 85.5)],
        )
        results = CostExplorerCollector().get_service_costs(date(2026, 2, 1), date(2026, 3, 1))

        assert len(results) == 2
        by_service = {r.service: r for r in results}
        assert by_service["Amazon EC2"].cost == pytest.approx(450.0)
        assert by_service["Amazon S3"].cost == pytest.approx(85.5)

    def test_excludes_specified_services(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01",
            [("Amazon EC2", 450.0), ("Tax", 10.0), ("Support", 5.0)],
        )
        results = CostExplorerCollector(excluded_services=["Tax", "Support"]).get_service_costs(
            date(2026, 2, 1), date(2026, 3, 1)
        )
        assert len(results) == 1
        assert results[0].service == "Amazon EC2"

    def test_no_exclusions_returns_all_services(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01", [("Amazon EC2", 450.0), ("Tax", 10.0)],
        )
        assert len(CostExplorerCollector().get_service_costs(date(2026, 2, 1), date(2026, 3, 1))) == 2

    def test_paginates_service_costs(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = [
            _service_response("2026-02-01", "2026-03-01", [("Amazon EC2", 450.0)], next_token="p2"),
            _service_response("2026-02-01", "2026-03-01", [("Amazon S3", 85.5)]),
        ]
        results = CostExplorerCollector().get_service_costs(date(2026, 2, 1), date(2026, 3, 1))
        assert len(results) == 2
        assert mock_client.get_cost_and_usage.call_count == 2

    def test_defaults_to_monthly_granularity(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01", []
        )
        CostExplorerCollector().get_service_costs(date(2026, 2, 1), date(2026, 3, 1))
        assert mock_client.get_cost_and_usage.call_args[1]["Granularity"] == "MONTHLY"

    def test_daily_granularity_passed_through(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-02-08", []
        )
        CostExplorerCollector().get_service_costs(
            date(2026, 2, 1), date(2026, 2, 8), granularity="DAILY"
        )
        assert mock_client.get_cost_and_usage.call_args[1]["Granularity"] == "DAILY"

    def test_passes_group_by_service(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01", []
        )
        CostExplorerCollector().get_service_costs(date(2026, 2, 1), date(2026, 3, 1))
        kwargs = mock_client.get_cost_and_usage.call_args[1]
        assert kwargs["GroupBy"] == [{"Type": "DIMENSION", "Key": "SERVICE"}]


class TestGetUsageTypeCosts:
    def test_asks_for_one_service_by_usage_type_and_sums_the_periods(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = [
            _service_response("2026-01-30", "2026-02-01", [("EBS:VolumeUsage.gp3", 4.0)], "t"),
            _service_response(
                "2026-02-01", "2026-03-01",
                [("EBS:VolumeUsage.gp3", 36.0), ("NatGateway-Hours", 30.0)],
            ),
        ]

        usage = CostExplorerCollector().get_usage_type_costs(
            date(2026, 1, 30), date(2026, 3, 1), "EC2 - Other"
        )

        assert usage == {"EBS:VolumeUsage.gp3": 40.0, "NatGateway-Hours": 30.0}
        request = mock_client.get_cost_and_usage.call_args_list[0][1]
        assert request["Filter"] == {"Dimensions": {"Key": "SERVICE", "Values": ["EC2 - Other"]}}
        assert request["GroupBy"] == [{"Type": "DIMENSION", "Key": "USAGE_TYPE"}]


class TestDateRange:
    """`today` is still running, so every window ends at yesterday (end is exclusive)."""

    @pytest.mark.parametrize("lookback", [7, 14, 30, 90])
    def test_windows_are_full_days_contiguous_and_equal(self, lookback):
        today = date(2026, 3, 1)  # day boundary: the window must not reach into March
        current_start, end, prior_start = _date_range(today, lookback)
        assert end == today
        assert (end - current_start).days == lookback
        assert (current_start - prior_start).days == lookback
