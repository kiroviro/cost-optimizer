"""Tags collector — cost allocation tag coverage via Cost Explorer."""
from __future__ import annotations

import boto3
from botocore.exceptions import ClientError
from tenacity import retry, stop_after_attempt, wait_exponential

_RETRY = dict(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)


class TagsCollector:
    def __init__(self) -> None:
        # Cost Explorer is a global service; always use us-east-1.
        self._ce = boto3.client("ce", region_name="us-east-1")

    @retry(**_RETRY)
    def get_untagged_costs(
        self,
        tag_keys: list[str],
        start: str,
        end: str,
    ) -> list[dict]:
        """Return cost breakdown by service for each tag key, showing tagged vs untagged.

        For each tag key, calls GetCostAndUsage grouped by (SERVICE, TAG:key).
        The tag key must be activated as a cost allocation tag in the AWS Billing
        console, otherwise all spend appears as untagged.

        Args:
            tag_keys: Required tag keys to audit (e.g. ["Environment", "Team"]).
            start: Start date in YYYY-MM-DD format (inclusive).
            end: End date in YYYY-MM-DD format (exclusive).

        Returns:
            One dict per tag key:
            {
                "tag_key": "Environment",
                "groups": [
                    {"service": "Amazon EC2", "tag_value": "prod", "cost": 500.0},
                    {"service": "Amazon EC2", "tag_value": "",     "cost": 200.0},
                    ...
                ]
            }
        """
        results: list[dict] = []
        for tag_key in tag_keys:
            try:
                resp = self._ce.get_cost_and_usage(
                    TimePeriod={"Start": start, "End": end},
                    Granularity="MONTHLY",
                    GroupBy=[
                        {"Type": "DIMENSION", "Key": "SERVICE"},
                        {"Type": "TAG", "Key": tag_key},
                    ],
                    Metrics=["UnblendedCost"],
                )
            except ClientError:
                # Skip tag keys the account can't query (e.g. tag not activated).
                continue

            groups: list[dict] = []
            for period in resp.get("ResultsByTime", []):
                for group in period.get("Groups", []):
                    keys = group.get("Keys", [])
                    if len(keys) < 2:
                        continue
                    service = keys[0]
                    # CE encodes tag values as "TagKey$TagValue"; empty after "$" means untagged.
                    tag_part = keys[1]
                    tag_value = tag_part.split("$", 1)[1] if "$" in tag_part else ""
                    try:
                        cost = float(
                            group.get("Metrics", {})
                            .get("UnblendedCost", {})
                            .get("Amount", 0)
                            or 0
                        )
                    except (TypeError, ValueError):
                        cost = 0.0
                    groups.append({"service": service, "tag_value": tag_value, "cost": cost})

            results.append({"tag_key": tag_key, "groups": groups})
        return results
