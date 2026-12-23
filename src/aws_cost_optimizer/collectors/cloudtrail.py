"""CloudTrail collector — fetch cost-affecting infrastructure changes."""
from __future__ import annotations

from datetime import date, datetime, time, timezone

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from tenacity import retry, wait_exponential

from aws_cost_optimizer.collectors.regions import DEFAULT_REGION
from aws_cost_optimizer.collectors.retry import RETRY, error_label
from aws_cost_optimizer.models import ChangeEvent

# LookupEvents allows 2 requests per second per account: back off longer.
_RETRY = {**RETRY, "wait": wait_exponential(multiplier=1, min=2, max=30)}

# Maps CE service name → (CloudTrail event source, known cost-affecting event names).
# Only events that can plausibly increase spend are included; deletes/terminates
# are omitted because they reduce cost rather than explain a spike.
_EKS_EVENTS = (
    "eks.amazonaws.com",
    [
        "CreateCluster",
        "CreateNodegroup",
        "UpdateNodegroupConfig",
        "UpdateClusterConfig",
    ],
)

_SERVICE_TO_CT: dict[str, tuple[str, list[str]]] = {
    "Amazon Elastic Compute Cloud - Compute": (
        "ec2.amazonaws.com",
        [
            "RunInstances",
            "StartInstances",
            "ModifyInstanceType",
            "AllocateAddress",
            "CreateLaunchTemplate",
            "CreateLaunchTemplateVersion",
            "CreateAutoScalingGroup",
            "UpdateAutoScalingGroup",
            "ExecuteAutoScalingPolicy",
        ],
    ),
    "Amazon Relational Database Service": (
        "rds.amazonaws.com",
        [
            "CreateDBInstance",
            "ModifyDBInstance",
            "RestoreDBInstanceFromDBSnapshot",
            "RestoreDBInstanceToPointInTime",
            "CreateDBCluster",
            "ModifyDBCluster",
        ],
    ),
    "AWS Lambda": (
        "lambda.amazonaws.com",
        [
            "CreateFunction20150331",
            "UpdateFunctionCode20150331v2",
            "UpdateFunctionConfiguration20150331v2",
            "PublishVersion20150331",
        ],
    ),
    # NAT gateways are billed under "EC2 - Other" in Cost Explorer.
    "EC2 - Other": (
        "ec2.amazonaws.com",
        [
            "CreateNatGateway",
        ],
    ),
    # EKS under both its legacy and its current Cost Explorer name.
    "Amazon Elastic Container Service for Kubernetes": _EKS_EVENTS,
    "Amazon Elastic Kubernetes Service": _EKS_EVENTS,
    "Amazon Simple Storage Service": (
        "s3.amazonaws.com",
        [
            "CreateBucket",
            "PutBucketReplication",
        ],
    ),
    "Amazon CloudFront": (
        "cloudfront.amazonaws.com",
        [
            "CreateDistribution2020_05_31",
            "UpdateDistribution2020_05_31",
        ],
    ),
    "Amazon DynamoDB": (
        "dynamodb.amazonaws.com",
        [
            "CreateTable",
            "UpdateTable",
        ],
    ),
    "Amazon Elastic Load Balancing": (
        "elasticloadbalancing.amazonaws.com",
        [
            "CreateLoadBalancer",
            "CreateTargetGroup",
        ],
    ),
    "Amazon Virtual Private Cloud": (
        "ec2.amazonaws.com",
        [
            "CreateVpcEndpoint",
            "CreateTransitGateway",
        ],
    ),
}


class CloudTrailCollector:
    def __init__(self, region: str = DEFAULT_REGION) -> None:
        self._region = region
        self._ct = boto3.client("cloudtrail", region_name=region)
        # One line per lookup that failed, so a partial result is never silent.
        self.warnings: list[str] = []

    @retry(**_RETRY)
    def _lookup_page(self, lookup_kwargs: dict) -> dict:
        return self._ct.lookup_events(**lookup_kwargs)

    def get_cost_events(
        self,
        ce_service: str,
        start: date,
        end: date,
        max_events: int = 10,
    ) -> list[ChangeEvent]:
        """Return cost-affecting CloudTrail events for a CE service in the given window.

        Queries CloudTrail by EventSource (one call per service), then filters to
        the known cost-affecting event names for that service. Returns at most
        max_events results, sorted by event_time descending.

        Returns an empty list if the service is not mapped. Throttled calls are
        retried; when a lookup still fails (throttling, access denied) the
        events collected so far are returned and the failure is recorded in
        `self.warnings`.
        CloudTrail LookupEvents only covers the last 90 days.
        """
        if ce_service not in _SERVICE_TO_CT:
            return []

        event_source, known_events = _SERVICE_TO_CT[ce_service]
        known_set = set(known_events)

        start_dt = datetime.combine(start, time.min, tzinfo=timezone.utc)
        end_dt = datetime.combine(end, time.min, tzinfo=timezone.utc)

        results: list[ChangeEvent] = []
        next_token: str | None = None

        try:
            while len(results) < max_events:
                kwargs: dict = {
                    "LookupAttributes": [
                        {"AttributeKey": "EventSource", "AttributeValue": event_source}
                    ],
                    "StartTime": start_dt,
                    "EndTime": end_dt,
                    "MaxResults": 50,
                }
                if next_token:
                    kwargs["NextToken"] = next_token

                resp = self._lookup_page(kwargs)

                for evt in resp.get("Events", []):
                    if evt.get("EventName") not in known_set:
                        continue
                    resources = [
                        r.get("ResourceName") or r.get("ResourceType", "")
                        for r in evt.get("Resources", [])
                        if r.get("ResourceName") or r.get("ResourceType")
                    ]
                    results.append(ChangeEvent(
                        event_time=evt["EventTime"],
                        event_name=evt.get("EventName", ""),
                        username=evt.get("Username", ""),
                        resources=resources,
                        region=self._region,
                    ))
                    if len(results) >= max_events:
                        break

                next_token = resp.get("NextToken")
                if not next_token:
                    break

        except (ClientError, BotoCoreError) as error:
            self.warnings.append(
                f"CloudTrail lookup for {ce_service} in {self._region} failed "
                f"({error_label(error)}): "
                f"{len(results)} event(s) collected before the error"
            )

        results.sort(key=lambda e: e.event_time, reverse=True)
        return results
