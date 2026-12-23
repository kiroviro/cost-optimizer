"""CloudWatch metrics collector.

Supports resource auto-discovery and metric fetching for EC2, RDS, Lambda,
ALB, EKS, EBS, S3, NAT Gateway, and CloudFront.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from tenacity import retry

from aws_cost_optimizer.collectors.regions import DEFAULT_REGION
from aws_cost_optimizer.collectors.retry import RETRY, error_label
from aws_cost_optimizer.models import MetricSummary

# Window string → (lookback_days, period_seconds)
_WINDOWS: dict[str, tuple[int, int]] = {
    "1d": (1, 300),
    "3d": (3, 900),
    "7d": (7, 3600),
    "2w": (14, 3600),
    "1m": (30, 14400),
    "1q": (90, 86400),
}

SUPPORTED_SERVICES = ["ec2", "rds", "lambda", "alb", "eks", "ebs", "s3", "natgateway", "cloudfront"]


@dataclass
class _Resource:
    service: str
    resource_id: str
    resource_name: str
    dimensions: list[dict]


@dataclass
class _MetricDef:
    metric_name: str
    namespace: str
    stat: str
    unit: str


_METRICS: dict[str, list[_MetricDef]] = {
    "ec2": [
        _MetricDef("CPUUtilization", "AWS/EC2", "Average", "Percent"),
        _MetricDef("NetworkIn", "AWS/EC2", "Sum", "Bytes"),
        _MetricDef("NetworkOut", "AWS/EC2", "Sum", "Bytes"),
    ],
    "rds": [
        _MetricDef("CPUUtilization", "AWS/RDS", "Average", "Percent"),
        _MetricDef("DatabaseConnections", "AWS/RDS", "Average", "Count"),
        _MetricDef("ReadIOPS", "AWS/RDS", "Average", "Count/Second"),
        _MetricDef("WriteIOPS", "AWS/RDS", "Average", "Count/Second"),
    ],
    "lambda": [
        _MetricDef("Invocations", "AWS/Lambda", "Sum", "Count"),
        _MetricDef("Duration", "AWS/Lambda", "Average", "Milliseconds"),
        _MetricDef("Errors", "AWS/Lambda", "Sum", "Count"),
    ],
    "alb": [
        _MetricDef("RequestCount", "AWS/ApplicationELB", "Sum", "Count"),
        _MetricDef("TargetResponseTime", "AWS/ApplicationELB", "Average", "Seconds"),
        _MetricDef("HTTPCode_Target_5XX_Count", "AWS/ApplicationELB", "Sum", "Count"),
    ],
    "eks": [
        _MetricDef("node_cpu_utilization", "ContainerInsights", "Average", "Percent"),
        _MetricDef("node_memory_utilization", "ContainerInsights", "Average", "Percent"),
        _MetricDef("pod_cpu_utilization", "ContainerInsights", "Average", "Percent"),
    ],
    "ebs": [
        _MetricDef("VolumeReadOps", "AWS/EBS", "Sum", "Count"),
        _MetricDef("VolumeWriteOps", "AWS/EBS", "Sum", "Count"),
        _MetricDef("VolumeThroughputPercentage", "AWS/EBS", "Average", "Percent"),
    ],
    "s3": [
        # S3 CloudWatch metrics are daily-only and have a ~2-day delay.
        _MetricDef("BucketSizeBytes", "AWS/S3", "Average", "Bytes"),
        _MetricDef("NumberOfObjects", "AWS/S3", "Average", "Count"),
    ],
    "natgateway": [
        _MetricDef("BytesInFromSource", "AWS/NatGateway", "Sum", "Bytes"),
        _MetricDef("BytesOutToDestination", "AWS/NatGateway", "Sum", "Bytes"),
        _MetricDef("ActiveConnectionCount", "AWS/NatGateway", "Average", "Count"),
    ],
    "cloudfront": [
        # CloudFront publishes metrics only to us-east-1: collect_metrics reads
        # it through a us-east-1 collector whatever regions were asked for.
        _MetricDef("Requests", "AWS/CloudFront", "Sum", "Count"),
        _MetricDef("BytesDownloaded", "AWS/CloudFront", "Sum", "Bytes"),
        _MetricDef("TotalErrorRate", "AWS/CloudFront", "Average", "Percent"),
    ],
}


def parse_window(window: str) -> tuple[datetime, datetime, int]:
    """Parse a window string into (start, end, period_seconds).

    Raises ValueError for unknown window strings.
    """
    if window not in _WINDOWS:
        raise ValueError(f"Invalid window '{window}'. Choose from: {', '.join(_WINDOWS)}")
    lookback_days, period = _WINDOWS[window]
    end = datetime.now(tz=timezone.utc)
    start = end - timedelta(days=lookback_days)
    return start, end, period


class CloudWatchCollector:
    def __init__(self, region: str = DEFAULT_REGION):
        self._region = region
        self._cw = boto3.client("cloudwatch", region_name=region)
        self._ec2 = boto3.client("ec2", region_name=region)
        self._rds = boto3.client("rds", region_name=region)
        self._lambda = boto3.client("lambda", region_name=region)
        self._elbv2 = boto3.client("elbv2", region_name=region)
        self._eks = boto3.client("eks", region_name=region)
        self._s3 = boto3.client("s3", region_name=region)
        self._cloudfront = boto3.client("cloudfront", region_name=region)
        # One line per service that could not be read.
        self.warnings: list[str] = []

    def get_metrics(self, services: list[str], window: str = "7d") -> list[MetricSummary]:
        """Fetch per-resource and fleet-aggregate metrics for the given services.

        Returns a flat list of MetricSummary objects — one per resource+metric,
        plus one fleet-level aggregate per service+metric (resource_id=None).
        A service that fails (access denied, throttling after retries) is
        recorded in `self.warnings`; the other services are still returned.
        """
        start, end, period = parse_window(window)
        summaries: list[MetricSummary] = []

        for service in services:
            key = service.lower()
            if key not in _METRICS:
                continue
            try:
                per_resource = self._service_metrics(key, start, end, period)
            except (ClientError, BotoCoreError) as error:
                self.warnings.append(
                    f"CloudWatch metrics for {key} in {self._region} unavailable "
                    f"({error_label(error)})"
                )
                continue
            summaries.extend(per_resource)
            summaries.extend(_aggregate_fleet(per_resource))

        return summaries

    @retry(**RETRY)
    def _service_metrics(
        self, key: str, start: datetime, end: datetime, period: int
    ) -> list[MetricSummary]:
        """Per-resource metrics of one service; empty when it has no resources."""
        resources = self._list_resources(key)
        if not resources:
            return []
        # S3 only publishes daily metrics; force daily period regardless of window.
        if key == "s3":
            period = 86400
        return self._fetch_service_metrics(resources, _METRICS[key], start, end, period)

    # ── Resource discovery ──────────────────────────────────────────────────

    def _list_resources(self, service: str) -> list[_Resource]:
        handlers = {
            "ec2": self._list_ec2,
            "rds": self._list_rds,
            "lambda": self._list_lambda,
            "alb": self._list_alb,
            "eks": self._list_eks,
            "ebs": self._list_ebs,
            "s3": self._list_s3,
            "natgateway": self._list_natgateways,
            "cloudfront": self._list_cloudfront,
        }
        return handlers[service]()

    def _list_ec2(self) -> list[_Resource]:
        resources: list[_Resource] = []
        paginator = self._ec2.get_paginator("describe_instances")
        for page in paginator.paginate(
            Filters=[{"Name": "instance-state-name", "Values": ["running"]}]
        ):
            for reservation in page["Reservations"]:
                for inst in reservation["Instances"]:
                    iid = inst["InstanceId"]
                    name = _tag(inst.get("Tags", []), "Name") or iid
                    resources.append(_Resource(
                        "EC2", iid, name, [{"Name": "InstanceId", "Value": iid}]
                    ))
        return resources

    def _list_rds(self) -> list[_Resource]:
        resources: list[_Resource] = []
        paginator = self._rds.get_paginator("describe_db_instances")
        for page in paginator.paginate():
            for db in page["DBInstances"]:
                iid = db["DBInstanceIdentifier"]
                resources.append(_Resource(
                    "RDS", iid, iid, [{"Name": "DBInstanceIdentifier", "Value": iid}]
                ))
        return resources

    def _list_lambda(self) -> list[_Resource]:
        resources: list[_Resource] = []
        paginator = self._lambda.get_paginator("list_functions")
        for page in paginator.paginate():
            for fn in page["Functions"]:
                name = fn["FunctionName"]
                resources.append(_Resource(
                    "Lambda", name, name, [{"Name": "FunctionName", "Value": name}]
                ))
        return resources

    def _list_alb(self) -> list[_Resource]:
        resources: list[_Resource] = []
        paginator = self._elbv2.get_paginator("describe_load_balancers")
        for page in paginator.paginate():
            for lb in page["LoadBalancers"]:
                if lb.get("Type") != "application":
                    continue
                arn = lb["LoadBalancerArn"]
                # CloudWatch ALB dimension is the ARN suffix after "loadbalancer/"
                dim_val = arn.split("loadbalancer/", 1)[-1]
                resources.append(_Resource(
                    "ALB", arn, lb["LoadBalancerName"],
                    [{"Name": "LoadBalancer", "Value": dim_val}],
                ))
        return resources

    def _list_eks(self) -> list[_Resource]:
        return [
            _Resource("EKS", name, name, [{"Name": "ClusterName", "Value": name}])
            for name in self._eks.list_clusters().get("clusters", [])
        ]

    def _list_ebs(self) -> list[_Resource]:
        resources: list[_Resource] = []
        paginator = self._ec2.get_paginator("describe_volumes")
        for page in paginator.paginate(Filters=[{"Name": "status", "Values": ["in-use"]}]):
            for vol in page["Volumes"]:
                vid = vol["VolumeId"]
                name = _tag(vol.get("Tags", []), "Name") or vid
                resources.append(_Resource(
                    "EBS", vid, name, [{"Name": "VolumeId", "Value": vid}]
                ))
        return resources

    def _list_s3(self) -> list[_Resource]:
        return [
            _Resource(
                "S3", b["Name"], b["Name"],
                [
                    {"Name": "BucketName", "Value": b["Name"]},
                    {"Name": "StorageType", "Value": "StandardStorage"},
                ],
            )
            for b in self._s3.list_buckets().get("Buckets", [])
        ]

    def _list_natgateways(self) -> list[_Resource]:
        resources: list[_Resource] = []
        paginator = self._ec2.get_paginator("describe_nat_gateways")
        for page in paginator.paginate(Filters=[{"Name": "state", "Values": ["available"]}]):
            for ngw in page["NatGateways"]:
                ngw_id = ngw["NatGatewayId"]
                name = _tag(ngw.get("Tags", []), "Name") or ngw_id
                resources.append(_Resource(
                    "NAT Gateway", ngw_id, name,
                    [{"Name": "NatGatewayId", "Value": ngw_id}],
                ))
        return resources

    def _list_cloudfront(self) -> list[_Resource]:
        items = (
            self._cloudfront.list_distributions()
            .get("DistributionList", {})
            .get("Items", [])
        )
        return [
            _Resource(
                "CloudFront", dist["Id"], dist.get("Comment") or dist["Id"],
                [
                    {"Name": "DistributionId", "Value": dist["Id"]},
                    {"Name": "Region", "Value": "Global"},
                ],
            )
            for dist in items
        ]

    # ── Metric fetching ─────────────────────────────────────────────────────

    def _fetch_service_metrics(
        self,
        resources: list[_Resource],
        metric_defs: list[_MetricDef],
        start: datetime,
        end: datetime,
        period: int,
    ) -> list[MetricSummary]:
        """Build and execute get_metric_data queries for all resources × metrics."""
        query_map: dict[str, tuple[_Resource, _MetricDef]] = {}
        queries: list[dict] = []

        for r_idx, resource in enumerate(resources):
            for m_idx, mdef in enumerate(metric_defs):
                qid = f"q{r_idx}m{m_idx}"
                query_map[qid] = (resource, mdef)
                queries.append({
                    "Id": qid,
                    "MetricStat": {
                        "Metric": {
                            "Namespace": mdef.namespace,
                            "MetricName": mdef.metric_name,
                            "Dimensions": resource.dimensions,
                        },
                        "Period": period,
                        "Stat": mdef.stat,
                    },
                    "ReturnData": True,
                })

        values_map: dict[str, list[float]] = {}
        for batch in _batched(queries, 500):
            for page in self._paginate_metric_data(batch, start, end):
                for result in page["MetricDataResults"]:
                    qid = result["Id"]
                    values_map.setdefault(qid, []).extend(result.get("Values", []))

        summaries: list[MetricSummary] = []
        for qid, (resource, mdef) in query_map.items():
            values = values_map.get(qid, [])
            if not values:
                continue
            summaries.append(MetricSummary(
                service=resource.service,
                metric_name=mdef.metric_name,
                unit=mdef.unit,
                avg=sum(values) / len(values),
                max=max(values),
                min=min(values),
                resource_id=resource.resource_id,
                resource_name=resource.resource_name,
            ))
        return summaries

    def _paginate_metric_data(
        self, queries: list[dict], start: datetime, end: datetime
    ) -> Iterator[dict]:
        """Yield pages from get_metric_data."""
        next_token = None
        while True:
            kwargs: dict = {"MetricDataQueries": queries, "StartTime": start, "EndTime": end}
            if next_token:
                kwargs["NextToken"] = next_token
            response = self._cw.get_metric_data(**kwargs)
            yield response
            next_token = response.get("NextToken")
            if not next_token:
                break


# ── Several regions ─────────────────────────────────────────────────────────

# CloudFront is a global service: its metrics exist only in us-east-1.
_GLOBAL_SERVICES = {"cloudfront"}
_GLOBAL_METRICS_REGION = "us-east-1"
GLOBAL_REGION_LABEL = "global"


def collect_metrics(
    regions: list[str], services: list[str], window: str = "7d"
) -> tuple[list[MetricSummary], list[str]]:
    """Fetch metrics from every region. Returns (metrics, warnings).

    Per-resource rows carry their region. Fleet aggregates (resource_id=None)
    are computed once per service+metric across all regions. A global service
    is read once, whatever regions were asked for. `warnings` has one line
    per service and region that could not be read.
    """
    regional = [s for s in services if s.lower() not in _GLOBAL_SERVICES]
    global_services = [s for s in services if s.lower() in _GLOBAL_SERVICES]
    # (region of the clients, region label on the rows, services to read there)
    plan = [(region, region, regional) for region in regions] if regional else []
    if global_services:
        plan.append((_GLOBAL_METRICS_REGION, GLOBAL_REGION_LABEL, global_services))

    by_service: dict[str, list[MetricSummary]] = {}
    warnings: list[str] = []
    for client_region, label, wanted in plan:
        collector = CloudWatchCollector(client_region)
        for metric in collector.get_metrics(wanted, window):
            if metric.resource_id is None:
                continue  # the fleet is aggregated below, across regions
            metric.region = label
            by_service.setdefault(metric.service, []).append(metric)
        warnings.extend(collector.warnings)

    metrics: list[MetricSummary] = []
    for per_resource in by_service.values():
        metrics.extend(per_resource)
        metrics.extend(_aggregate_fleet(per_resource))
    return metrics, warnings


# ── Module-level helpers ────────────────────────────────────────────────────

def _tag(tags: list[dict], key: str) -> str | None:
    return next((t["Value"] for t in tags if t["Key"] == key), None)


def _batched(items: list, n: int) -> Iterator[list]:
    for i in range(0, len(items), n):
        yield items[i: i + n]


def _aggregate_fleet(per_resource: list[MetricSummary]) -> list[MetricSummary]:
    """Compute fleet-wide avg/max/min for each metric (resource_id=None)."""
    by_metric: dict[str, list[MetricSummary]] = {}
    for s in per_resource:
        by_metric.setdefault(s.metric_name, []).append(s)

    return [
        MetricSummary(
            service=items[0].service,
            metric_name=metric_name,
            unit=items[0].unit,
            avg=sum(i.avg for i in items) / len(items),
            max=max(i.max for i in items),
            min=min(i.min for i in items),
            resource_id=None,
            resource_name=None,
        )
        for metric_name, items in by_metric.items()
    ]
