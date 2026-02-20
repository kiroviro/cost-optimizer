"""Recommendations collector — additional AWS data for heuristic analysis.

Fetches data not covered by existing collectors:
  - Unattached EBS volumes (EC2 describe_volumes, state=available)
  - EC2 rightsizing recommendations (Cost Explorer Rightsizing API)
"""
from __future__ import annotations

import boto3
from botocore.exceptions import ClientError
from tenacity import retry, stop_after_attempt, wait_exponential

_RETRY = dict(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)


class RecommendationsCollector:
    def __init__(self, region: str = "us-east-1"):
        self._ec2 = boto3.client("ec2", region_name=region)
        # Cost Explorer is a global service; always use us-east-1.
        self._ce = boto3.client("ce", region_name="us-east-1")

    @retry(**_RETRY)
    def get_unattached_volumes(self) -> list[dict]:
        """Return EBS volumes not attached to any instance (state=available)."""
        volumes: list[dict] = []
        paginator = self._ec2.get_paginator("describe_volumes")
        for page in paginator.paginate(
            Filters=[{"Name": "status", "Values": ["available"]}]
        ):
            volumes.extend(page["Volumes"])
        return volumes

    def get_rightsizing_recommendations(self) -> list[dict]:
        """Return EC2 rightsizing recommendations from Cost Explorer.

        Returns an empty list when the feature is not enabled or access is denied.
        Rightsizing Recommendations requires at least 14 days of usage data and
        the Cost Optimization Hub or Rightsizing feature enabled in Cost Explorer.
        """
        results: list[dict] = []
        next_token: str | None = None
        _DEGRADED_CODES = {"AccessDeniedException", "OptInRequired", "ResourceNotFoundException"}
        try:
            while True:
                kwargs: dict = {
                    "Service": "AmazonEC2",
                    "Configuration": {
                        "RecommendationTarget": "SAME_INSTANCE_FAMILY",
                        "BenefitsConsidered": True,
                    },
                }
                if next_token:
                    kwargs["NextPageToken"] = next_token
                resp = self._ce.get_rightsizing_recommendation(**kwargs)
                results.extend(resp.get("RightsizingRecommendations", []))
                next_token = resp.get("NextPageToken")
                if not next_token:
                    break
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _DEGRADED_CODES:
                return results
            raise
        return results
