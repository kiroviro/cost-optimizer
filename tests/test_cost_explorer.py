"""Unit tests for CostExplorerCollector — boto3 client is mocked, no AWS calls."""
from datetime import date
from unittest.mock import MagicMock, call, patch

import pytest

from aws_cost_optimizer.collectors.cost_explorer import CostExplorerCollector


def _daily_response(days: list[tuple[str, str, float]], next_token: str | None = None) -> dict:
    """Build a get_cost_and_usage response for daily granularity."""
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
    """Build a get_cost_and_usage response for monthly/service granularity."""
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
        collector = CostExplorerCollector()
        results = collector.get_daily_costs(date(2026, 2, 1), date(2026, 2, 4))

        assert len(results) == 3
        assert results[0].date == date(2026, 2, 1)
        assert results[0].total_cost == pytest.approx(100.0)
        assert results[0].currency == "USD"
        assert results[2].total_cost == pytest.approx(150.0)

    def test_paginates_until_no_next_token(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = [
            _daily_response([("2026-02-01", "2026-02-02", 100.0)], next_token="page2"),
            _daily_response([("2026-02-02", "2026-02-03", 200.0)]),
        ]
        collector = CostExplorerCollector()
        results = collector.get_daily_costs(date(2026, 2, 1), date(2026, 2, 3))

        assert len(results) == 2
        assert mock_client.get_cost_and_usage.call_count == 2
        # Second call must include the NextPageToken
        second_call_kwargs = mock_client.get_cost_and_usage.call_args_list[1][1]
        assert second_call_kwargs["NextPageToken"] == "page2"

    def test_passes_correct_date_range(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _daily_response([])
        collector = CostExplorerCollector()
        collector.get_daily_costs(date(2026, 2, 1), date(2026, 3, 1))

        kwargs = mock_client.get_cost_and_usage.call_args[1]
        assert kwargs["TimePeriod"] == {"Start": "2026-02-01", "End": "2026-03-01"}
        assert kwargs["Granularity"] == "DAILY"

    def test_empty_response_returns_empty_list(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _daily_response([])
        collector = CostExplorerCollector()
        results = collector.get_daily_costs(date(2026, 2, 1), date(2026, 2, 2))
        assert results == []


class TestGetServiceCosts:
    def test_returns_service_costs(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01",
            [("Amazon EC2", 450.0), ("Amazon S3", 85.5)],
        )
        collector = CostExplorerCollector()
        results = collector.get_service_costs(date(2026, 2, 1), date(2026, 3, 1))

        assert len(results) == 2
        by_service = {r.service: r for r in results}
        assert by_service["Amazon EC2"].cost == pytest.approx(450.0)
        assert by_service["Amazon S3"].cost == pytest.approx(85.5)
        assert by_service["Amazon EC2"].period_start == date(2026, 2, 1)

    def test_excludes_specified_services(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01",
            [("Amazon EC2", 450.0), ("Tax", 10.0), ("Support", 5.0)],
        )
        collector = CostExplorerCollector(excluded_services=["Tax", "Support"])
        results = collector.get_service_costs(date(2026, 2, 1), date(2026, 3, 1))

        assert len(results) == 1
        assert results[0].service == "Amazon EC2"

    def test_no_exclusions_returns_all_services(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01",
            [("Amazon EC2", 450.0), ("Tax", 10.0)],
        )
        collector = CostExplorerCollector()
        results = collector.get_service_costs(date(2026, 2, 1), date(2026, 3, 1))
        assert len(results) == 2

    def test_paginates_service_costs(self, mock_client):
        mock_client.get_cost_and_usage.side_effect = [
            _service_response("2026-02-01", "2026-03-01", [("Amazon EC2", 450.0)], next_token="p2"),
            _service_response("2026-02-01", "2026-03-01", [("Amazon S3", 85.5)]),
        ]
        collector = CostExplorerCollector()
        results = collector.get_service_costs(date(2026, 2, 1), date(2026, 3, 1))

        assert len(results) == 2
        assert mock_client.get_cost_and_usage.call_count == 2

    def test_passes_correct_query_parameters(self, mock_client):
        mock_client.get_cost_and_usage.return_value = _service_response(
            "2026-02-01", "2026-03-01", []
        )
        collector = CostExplorerCollector()
        collector.get_service_costs(date(2026, 2, 1), date(2026, 3, 1))

        kwargs = mock_client.get_cost_and_usage.call_args[1]
        assert kwargs["Granularity"] == "MONTHLY"
        assert kwargs["GroupBy"] == [{"Type": "DIMENSION", "Key": "SERVICE"}]


class TestDateRange:
    """Tests for the CLI date range helper to verify the off-by-one fix."""

    def test_date_range_produces_exact_lookback_days(self):
        from datetime import timedelta

        from aws_cost_optimizer.cli import _date_range

        today = date(2026, 2, 20)
        for lookback in [7, 14, 30, 90]:
            current_start, end, prior_start = _date_range(today, lookback)
            # end is exclusive so actual days = (end - current_start).days
            actual_days = (end - current_start).days
            assert actual_days == lookback, f"lookback={lookback} produced {actual_days} days"

    def test_prior_window_same_length_as_current(self):
        from aws_cost_optimizer.cli import _date_range

        today = date(2026, 2, 20)
        current_start, end, prior_start = _date_range(today, 30)
        current_days = (end - current_start).days
        prior_days = (current_start - prior_start).days
        assert current_days == prior_days

    def test_end_is_day_after_today(self):
        from datetime import timedelta

        from aws_cost_optimizer.cli import _date_range

        today = date(2026, 2, 20)
        _, end, _ = _date_range(today, 30)
        assert end == today + timedelta(days=1)

    def test_windows_are_contiguous(self):
        from aws_cost_optimizer.cli import _date_range

        today = date(2026, 2, 20)
        current_start, _, prior_start = _date_range(today, 30)
        # prior window ends exactly where current window starts
        from datetime import timedelta
        assert prior_start + timedelta(days=30) == current_start
