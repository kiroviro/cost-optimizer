from collections.abc import Iterator
from datetime import date

import boto3
from tenacity import retry

from aws_cost_optimizer.collectors.retry import RETRY
from aws_cost_optimizer.models import DailyCost, ServiceCost

class CostExplorerCollector:
    def __init__(self, excluded_services: list[str] | None = None):
        self._client = boto3.client("ce", region_name="us-east-1")
        self._excluded = set(excluded_services or [])

    def _paginate(self, base_kwargs: dict) -> Iterator[dict]:
        """Yield each page of get_cost_and_usage responses."""
        next_token = None
        while True:
            kwargs = {**base_kwargs}
            if next_token:
                kwargs["NextPageToken"] = next_token
            response = self._client.get_cost_and_usage(**kwargs)
            yield response
            next_token = response.get("NextPageToken")
            if not next_token:
                break

    @retry(**RETRY)
    def get_daily_costs(self, start: date, end: date) -> list[DailyCost]:
        """Fetch total daily spend for the given date range (end is exclusive)."""
        results: list[DailyCost] = []
        base_kwargs = {
            "TimePeriod": {"Start": start.isoformat(), "End": end.isoformat()},
            "Granularity": "DAILY",
            "Metrics": ["UnblendedCost"],
        }
        for response in self._paginate(base_kwargs):
            for item in response["ResultsByTime"]:
                cost = float(item["Total"]["UnblendedCost"]["Amount"])
                currency = item["Total"]["UnblendedCost"]["Unit"]
                period_start = date.fromisoformat(item["TimePeriod"]["Start"])
                results.append(DailyCost(date=period_start, total_cost=cost, currency=currency))
        return results

    @retry(**RETRY)
    def get_usage_type_costs(self, start: date, end: date, service: str) -> dict[str, float]:
        """Spend of one service by usage type, summed over the range (end is exclusive).

        Tells apart what Cost Explorer bundles in one service, such as EBS
        volumes and NAT gateways inside "EC2 - Other".
        """
        usage: dict[str, float] = {}
        base_kwargs = {
            "TimePeriod": {"Start": start.isoformat(), "End": end.isoformat()},
            "Granularity": "MONTHLY",
            "Metrics": ["UnblendedCost"],
            "Filter": {"Dimensions": {"Key": "SERVICE", "Values": [service]}},
            "GroupBy": [{"Type": "DIMENSION", "Key": "USAGE_TYPE"}],
        }
        for response in self._paginate(base_kwargs):
            for item in response["ResultsByTime"]:
                for group in item.get("Groups", []):
                    usage_type = group["Keys"][0]
                    cost = float(group["Metrics"]["UnblendedCost"]["Amount"])
                    usage[usage_type] = usage.get(usage_type, 0.0) + cost
        return usage

    @retry(**RETRY)
    def get_service_costs(
        self, start: date, end: date, granularity: str = "MONTHLY"
    ) -> list[ServiceCost]:
        """Fetch spend grouped by AWS service for the given date range (end is exclusive).

        Args:
            granularity: "MONTHLY" (default, for report command) or "DAILY"
                (for WoW/MoM/rolling anomaly detection over sub-month windows).
        """
        results: list[ServiceCost] = []
        base_kwargs = {
            "TimePeriod": {"Start": start.isoformat(), "End": end.isoformat()},
            "Granularity": granularity,
            "Metrics": ["UnblendedCost"],
            "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}],
        }
        for response in self._paginate(base_kwargs):
            for item in response["ResultsByTime"]:
                period_start = date.fromisoformat(item["TimePeriod"]["Start"])
                period_end = date.fromisoformat(item["TimePeriod"]["End"])
                for group in item.get("Groups", []):
                    service = group["Keys"][0]
                    if service in self._excluded:
                        continue
                    cost = float(group["Metrics"]["UnblendedCost"]["Amount"])
                    currency = group["Metrics"]["UnblendedCost"]["Unit"]
                    results.append(
                        ServiceCost(
                            service=service,
                            period_start=period_start,
                            period_end=period_end,
                            cost=cost,
                            currency=currency,
                        )
                    )
        return results
