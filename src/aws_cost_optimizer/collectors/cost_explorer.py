from datetime import date

import boto3
from tenacity import retry, stop_after_attempt, wait_exponential

from aws_cost_optimizer.models import DailyCost, ServiceCost


class CostExplorerCollector:
    def __init__(self, excluded_services: list[str] | None = None):
        self._client = boto3.client("ce", region_name="us-east-1")
        self._excluded = set(excluded_services or [])

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def get_daily_costs(self, start: date, end: date) -> list[DailyCost]:
        """Fetch total daily spend for the given date range (end is exclusive)."""
        results: list[DailyCost] = []
        next_token = None

        while True:
            kwargs: dict = {
                "TimePeriod": {
                    "Start": start.isoformat(),
                    "End": end.isoformat(),
                },
                "Granularity": "DAILY",
                "Metrics": ["UnblendedCost"],
            }
            if next_token:
                kwargs["NextPageToken"] = next_token

            response = self._client.get_cost_and_usage(**kwargs)

            for item in response["ResultsByTime"]:
                cost = float(item["Total"]["UnblendedCost"]["Amount"])
                currency = item["Total"]["UnblendedCost"]["Unit"]
                period_start = date.fromisoformat(item["TimePeriod"]["Start"])
                results.append(DailyCost(date=period_start, total_cost=cost, currency=currency))

            next_token = response.get("NextPageToken")
            if not next_token:
                break

        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def get_service_costs(self, start: date, end: date) -> list[ServiceCost]:
        """Fetch spend grouped by AWS service for the given date range (end is exclusive)."""
        results: list[ServiceCost] = []
        next_token = None

        while True:
            kwargs: dict = {
                "TimePeriod": {
                    "Start": start.isoformat(),
                    "End": end.isoformat(),
                },
                "Granularity": "MONTHLY",
                "Metrics": ["UnblendedCost"],
                "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}],
            }
            if next_token:
                kwargs["NextPageToken"] = next_token

            response = self._client.get_cost_and_usage(**kwargs)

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

            next_token = response.get("NextPageToken")
            if not next_token:
                break

        return results
