"""Recommendations collector — additional AWS data for heuristic analysis.

Fetches data not covered by existing collectors:
  - Unattached EBS volumes (EC2 describe_volumes, state=available)
  - EC2 rightsizing recommendations (Cost Explorer Rightsizing API)
  - Reserved Instance utilization and purchase recommendations
  - Savings Plans utilization and purchase recommendations
"""
from __future__ import annotations

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from tenacity import retry

from aws_cost_optimizer.collectors.regions import DEFAULT_REGION
from aws_cost_optimizer.collectors.retry import RETRY, error_label
from aws_cost_optimizer.models import RI_SERVICE_DISPLAY

# Services asked for RI purchase recommendations.
_RI_SERVICES = list(RI_SERVICE_DISPLAY)

# GetReservationUtilization reports one service per call and has no DynamoDB data.
_RI_UTILIZATION_SERVICES = [s for s in _RI_SERVICES if s != "Amazon DynamoDB"]

# Savings Plans types supported by GetSavingsPlansPurchaseRecommendation.
_SP_TYPES = ["COMPUTE_SP", "EC2_INSTANCE_SP", "SAGEMAKER_SP"]

# Cost Explorer answers with this code when the account has nothing of the kind
# (no reservations, no Savings Plans): an empty result, not a failure.
_NO_DATA_CODE = "DataUnavailableException"


class RecommendationsCollector:
    """Every method returns what it could read and never raises on an AWS error.

    A source that could not be read (access denied, feature not enabled,
    throttling) is recorded in `self.warnings`, so the caller can tell
    "nothing to recommend" from "could not look".
    """

    def __init__(self, regions: list[str] | None = None):
        # EBS volumes are regional: one EC2 client per scanned region.
        self._ec2_by_region = {
            region: boto3.client("ec2", region_name=region)
            for region in regions or [DEFAULT_REGION]
        }
        # Cost Explorer is a global service; always use us-east-1.
        self._ce = boto3.client("ce", region_name="us-east-1")
        self.warnings: list[str] = []

    def _record_failures(self, source: str, failed: dict[str, list[str]]) -> None:
        """Add one warning per error code. `failed` maps the code to what it hit."""
        for label, names in failed.items():
            if label == _NO_DATA_CODE:
                continue
            scope = f" for {', '.join(names)}" if names else ""
            self.warnings.append(f"{source} unavailable{scope} ({label})")

    def get_unattached_volumes(self) -> list[dict]:
        """Return EBS volumes not attached to any instance (state=available).

        Every scanned region is read; each volume carries its "Region".
        """
        volumes: list[dict] = []
        failed: dict[str, list[str]] = {}
        for region, ec2 in self._ec2_by_region.items():
            try:
                found = self._list_available_volumes(ec2)
            except (ClientError, BotoCoreError) as error:
                failed.setdefault(error_label(error), []).append(region)
                continue
            volumes.extend({**volume, "Region": region} for volume in found)
        self._record_failures("Unattached EBS volumes", failed)
        return volumes

    @retry(**RETRY)
    def _list_available_volumes(self, ec2) -> list[dict]:
        volumes: list[dict] = []
        paginator = ec2.get_paginator("describe_volumes")
        for page in paginator.paginate(
            Filters=[{"Name": "status", "Values": ["available"]}]
        ):
            volumes.extend(page["Volumes"])
        return volumes

    def get_rightsizing_recommendations(self) -> list[dict]:
        """Return EC2 rightsizing recommendations from Cost Explorer.

        Rightsizing Recommendations requires at least 14 days of usage data and
        the Cost Optimization Hub or Rightsizing feature enabled in Cost Explorer.
        """
        results: list[dict] = []
        next_token: str | None = None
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
        except ClientError as error:
            self._record_failures("EC2 rightsizing recommendations", {error_label(error): []})
        return results

    def get_ri_utilization(self, start: str, end: str) -> list[dict]:
        """Return RI utilization per service for the given date range (YYYY-MM-DD).

        The API cannot group by service, so each service is queried on its own
        with a SERVICE filter and the period total is read.

        Each dict has: service, utilization_pct, unrealized_savings, purchased_hours.
        Services without reservations are omitted.
        """
        results: list[dict] = []
        failed: dict[str, list[str]] = {}
        for service in _RI_UTILIZATION_SERVICES:
            try:
                resp = self._ce.get_reservation_utilization(
                    TimePeriod={"Start": start, "End": end},
                    Granularity="MONTHLY",
                    Filter={"Dimensions": {"Key": "SERVICE", "Values": [service]}},
                )
            except ClientError as error:
                failed.setdefault(error_label(error), []).append(RI_SERVICE_DISPLAY[service])
                continue

            util = resp.get("Total", {})
            try:
                utilization_pct = float(util.get("UtilizationPercentage") or 0)
                unrealized_savings = float(util.get("UnrealizedSavings") or 0)
                purchased_hours = float(util.get("PurchasedHours") or 0)
            except (TypeError, ValueError):
                continue
            if purchased_hours > 0:
                results.append({
                    "service": service,
                    "utilization_pct": utilization_pct,
                    "unrealized_savings": unrealized_savings,
                    "purchased_hours": purchased_hours,
                })
        self._record_failures("Reserved Instance utilization", failed)
        return results

    def get_sp_utilization(self, start: str, end: str) -> list[dict]:
        """Return account-level Savings Plans utilization for the given date range.

        Returns a list with one dict (total commitment/utilization), or empty list
        if no Savings Plans exist.
        """
        try:
            resp = self._ce.get_savings_plans_utilization(
                TimePeriod={"Start": start, "End": end},
            )
        except ClientError as error:
            self._record_failures("Savings Plans utilization", {error_label(error): []})
            return []

        total = resp.get("Total", {})
        util = total.get("Utilization", {})
        try:
            utilization_pct = float(util.get("UtilizationPercentage") or 0)
            unused_commitment = float(util.get("UnusedCommitment") or 0)
            total_commitment = float(util.get("TotalCommitment") or 0)
        except (TypeError, ValueError):
            return []

        if total_commitment == 0:
            return []
        return [{
            "utilization_pct": utilization_pct,
            "unused_commitment": unused_commitment,
            "total_commitment": total_commitment,
        }]

    def get_ri_purchase_recommendations(self) -> list[dict]:
        """Return CE RI purchase recommendations for all supported services.

        Each dict has: service, estimated_monthly_savings, recommendation_count.
        Services with no recommendation or zero savings are omitted.
        """
        results: list[dict] = []
        failed: dict[str, list[str]] = {}
        for service in _RI_SERVICES:
            try:
                resp = self._ce.get_reservation_purchase_recommendation(
                    Service=service,
                    LookbackPeriodInDays="THIRTY_DAYS",
                    TermInYears="ONE_YEAR",
                    PaymentOption="NO_UPFRONT",
                )
            except ClientError as error:
                failed.setdefault(error_label(error), []).append(RI_SERVICE_DISPLAY[service])
                continue

            for rec in resp.get("Recommendations", []):
                summary = rec.get("RecommendationSummary", {})
                try:
                    savings = float(summary.get("TotalEstimatedMonthlySavingsAmount") or 0)
                except (TypeError, ValueError):
                    continue
                if savings > 0:
                    results.append({
                        "service": service,
                        "estimated_monthly_savings": savings,
                        "recommendation_count": len(rec.get("RecommendationDetails", [])),
                    })
        self._record_failures("Reserved Instance purchase recommendations", failed)
        return results

    def get_sp_purchase_recommendations(self) -> list[dict]:
        """Return CE Savings Plans purchase recommendations for all SP types.

        Each dict has: sp_type, estimated_monthly_savings, hourly_commitment.
        SP types with no recommendation or zero savings are omitted.
        """
        results: list[dict] = []
        failed: dict[str, list[str]] = {}
        for sp_type in _SP_TYPES:
            try:
                resp = self._ce.get_savings_plans_purchase_recommendation(
                    SavingsPlansType=sp_type,
                    TermInYears="ONE_YEAR",
                    PaymentOption="NO_UPFRONT",
                    LookbackPeriodInDays="THIRTY_DAYS",
                )
            except ClientError as error:
                failed.setdefault(error_label(error), []).append(sp_type)
                continue

            rec = resp.get("SavingsPlansPurchaseRecommendation", {})
            summary = rec.get("SavingsPlansPurchaseRecommendationSummary", {})
            try:
                savings = float(summary.get("EstimatedMonthlySavingsAmount") or 0)
                hourly = float(summary.get("HourlyCommitmentToPurchase") or 0)
            except (TypeError, ValueError):
                continue
            if savings > 0:
                results.append({
                    "sp_type": sp_type,
                    "estimated_monthly_savings": savings,
                    "hourly_commitment": hourly,
                })
        self._record_failures("Savings Plans purchase recommendations", failed)
        return results
