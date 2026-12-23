import os
import sys
from datetime import date, datetime, timedelta, timezone

import click
from botocore.exceptions import BotoCoreError, ClientError

from aws_cost_optimizer.analyzers.anomaly import compute_rolling_baseline
from aws_cost_optimizer.analyzers.cost_trends import (
    compute_mtd,
    compute_period_delta,
    forecast_month_end,
    top_movers,
)
from aws_cost_optimizer.analyzers.correlate import correlate_changes
from aws_cost_optimizer.analyzers.llm import build_prompt
from aws_cost_optimizer.analyzers.metrics import classify_metrics
from aws_cost_optimizer.analyzers.recommendations import analyze_recommendations
from aws_cost_optimizer.analyzers.tags import analyze_tag_coverage
from aws_cost_optimizer.collectors.cloudtrail import CloudTrailCollector
from aws_cost_optimizer.collectors.cloudwatch import SUPPORTED_SERVICES, collect_metrics
from aws_cost_optimizer.collectors.cost_explorer import CostExplorerCollector
from aws_cost_optimizer.collectors.recommendations import RecommendationsCollector
from aws_cost_optimizer.collectors.regions import resolve_regions
from aws_cost_optimizer.collectors.retry import error_label
from aws_cost_optimizer.collectors.tags import TagsCollector
from aws_cost_optimizer.config import Config, load_config
from aws_cost_optimizer.models import (
    SEVERITY_RANK,
    CostTrend,
    MetricSummary,
    Recommendation,
    ServiceCost,
    Severity,
    SeverityThresholds,
)
from aws_cost_optimizer.reporters.llm import render_analysis_json, stream_analysis
from aws_cost_optimizer.reporters.terminal import (
    render_alerts,
    render_correlate,
    render_metrics,
    render_recommendations,
    render_report,
    render_tags,
)

# Maps CE API service names (the SERVICE dimension values that GetCostAndUsage
# returns) to the display names used by CloudWatchCollector.
# EKS is listed under both its legacy and its current name: the AWS API
# reference does not state which one the SERVICE dimension carries.
_CE_SERVICE_TO_KEY: dict[str, str] = {
    "Amazon Elastic Compute Cloud - Compute": "EC2",
    "Amazon Relational Database Service": "RDS",
    "AWS Lambda": "Lambda",
    "Amazon Elastic Load Balancing": "ALB",
    "Amazon Elastic Container Service for Kubernetes": "EKS",
    "Amazon Elastic Kubernetes Service": "EKS",
    "Amazon Simple Storage Service": "S3",
    "Amazon CloudFront": "CloudFront",
}

# "EC2 - Other" bundles EBS, NAT gateways, data transfer and Elastic IPs. Its
# usage types tell them apart; a region prefix such as "EUC1-" may precede them
# (EUC1-EBS:VolumeUsage.gp3, USE1-NatGateway-Hours, NatGateway-Bytes).
_EC2_OTHER = "EC2 - Other"
_EC2_OTHER_USAGE_TO_KEY: dict[str, str] = {
    "EBS:Volume": "EBS",
    "NatGateway": "NAT Gateway",
}


def _utc_today() -> date:
    """Today's date in UTC, the clock Cost Explorer reports by.

    Every cost window ends at this date (exclusive): the last day queried is
    yesterday, the last full day. Today's partial data would understate the
    current period against the full prior one.
    """
    return datetime.now(timezone.utc).date()


def _compute_alert_trends(
    mode: str,
    today: date,
    collector: CostExplorerCollector,
    thresholds: SeverityThresholds,
    baseline_window_weeks: int,
) -> list[CostTrend]:
    """Fetch service costs and compute anomaly trends for the requested mode."""
    end = today  # exclusive: the last full day is yesterday
    if mode == "wow":
        current_start = today - timedelta(days=7)
        prior_start = current_start - timedelta(days=7)
        current = collector.get_service_costs(current_start, end, granularity="DAILY")
        prior = collector.get_service_costs(prior_start, current_start, granularity="DAILY")
        return compute_period_delta(current, prior, thresholds)

    if mode == "mom":
        current_start = today - timedelta(days=30)
        prior_start = current_start - timedelta(days=30)
        current = collector.get_service_costs(current_start, end, granularity="DAILY")
        prior = collector.get_service_costs(prior_start, current_start, granularity="DAILY")
        return compute_period_delta(current, prior, thresholds)

    # rolling
    current_start = today - timedelta(days=7)
    current = collector.get_service_costs(current_start, end, granularity="DAILY")
    prior_weeks = []
    for i in range(baseline_window_weeks):
        w_end = current_start - timedelta(days=7 * i)
        w_start = w_end - timedelta(days=7)
        prior_weeks.append(collector.get_service_costs(w_start, w_end, granularity="DAILY"))
    return compute_rolling_baseline(current, prior_weeks, thresholds)


def _date_range(today: date, lookback: int) -> tuple[date, date, date]:
    """Return (current_start, end, prior_start) for the given lookback window.

    Both the current and prior windows are exactly `lookback` full days long.
    `end` is exclusive, as required by the Cost Explorer API, and equals
    `today`: the day still running is not queried.
    """
    end = today
    current_start = today - timedelta(days=lookback)
    prior_start = current_start - timedelta(days=lookback)
    return current_start, end, prior_start


# Model IDs change with every release: link to the list instead of copying it.
_MODELS_URL = "https://platform.claude.com/docs/en/models/overview"

_region_option = click.option(
    "--region",
    "regions",
    multiple=True,
    metavar="REGION",
    help=(
        "AWS region to scan. Repeat for several (e.g. --region eu-central-1 "
        "--region us-east-1); 'all' scans every region enabled for the account. "
        "Default: 'regions' in config, else the region of the AWS session."
    ),
)


def _resolve_regions(regions: tuple[str, ...], cfg: Config) -> list[str]:
    """Regions to scan for this run; see resolve_regions for the precedence."""
    try:
        return resolve_regions(list(regions), cfg.regions)
    except (ClientError, BotoCoreError) as error:
        raise click.ClickException(
            f"Could not list the regions enabled for this account ({error_label(error)}). "
            "Name the regions with --region instead of 'all'."
        ) from error


@click.group()
def main() -> None:
    """AWS Cost Optimizer — detect cost anomalies and surface recommendations."""


@main.command()
@click.option("--days", default=None, type=int, help="Lookback window in days (overrides config).")
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format.",
)
def report(days: int | None, config_path: str | None, output: str) -> None:
    """Show spend trends, MTD, top services by spend and WoW growth."""
    cfg = load_config(config_path)
    lookback = days if days is not None else cfg.lookback_days

    today = _utc_today()
    current_start, end, prior_start = _date_range(today, lookback)

    collector = CostExplorerCollector(excluded_services=cfg.excluded_services)

    daily_costs = collector.get_daily_costs(current_start, end)
    services_current = collector.get_service_costs(current_start, end)
    services_prior = collector.get_service_costs(prior_start, current_start)

    trends = compute_period_delta(services_current, services_prior, cfg.severity_thresholds)
    by_spend, by_growth = top_movers(trends, cfg.top_n_services)
    mtd = compute_mtd(daily_costs, today)
    forecast = forecast_month_end(daily_costs, today)

    render_report(
        daily_costs=daily_costs,
        top_by_spend=by_spend,
        top_by_growth=by_growth,
        mtd=mtd,
        forecast=forecast,
        days=lookback,
        output_format=output,
    )


@main.command()
@click.option(
    "--mode",
    type=click.Choice(["wow", "mom", "rolling"]),
    default="rolling",
    show_default=True,
    help="Comparison mode: week-over-week, month-over-month, or rolling baseline.",
)
@click.option(
    "--min-severity",
    type=click.Choice(["LOW", "MEDIUM", "HIGH"]),
    default="MEDIUM",
    show_default=True,
    help="Minimum severity level to include in output.",
)
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format.",
)
def alerts(mode: str, min_severity: str, config_path: str | None, output: str) -> None:
    """Detect cost anomalies. Exits non-zero if MEDIUM or HIGH anomalies are found.

    Modes:
      wow     — compare last 7 days to prior 7 days
      mom     — compare last 30 days to prior 30 days
      rolling — compare last 7 days to average of prior N weeks (see baseline_window_weeks)
    """
    cfg = load_config(config_path)
    today = _utc_today()
    collector = CostExplorerCollector(excluded_services=cfg.excluded_services)

    trends = _compute_alert_trends(
        mode, today, collector, cfg.severity_thresholds, cfg.baseline_window_weeks
    )

    min_sev = Severity(min_severity)
    filtered = [t for t in trends if SEVERITY_RANK[t.severity] >= SEVERITY_RANK[min_sev]]

    render_alerts(filtered, mode, min_severity, output)

    if any(t.severity in (Severity.MEDIUM, Severity.HIGH) for t in filtered):
        sys.exit(1)


@main.command()
@click.option(
    "--service",
    "services",
    multiple=True,
    type=click.Choice([*SUPPORTED_SERVICES, "all"]),
    help=(
        "Services to include. Repeat for multiple (e.g. --service ec2 --service rds). "
        "Defaults to metrics_services in config. Use 'all' for every supported service."
    ),
)
@click.option(
    "--window",
    type=click.Choice(["1d", "3d", "7d", "2w", "1m", "1q"]),
    default=None,
    show_default=True,
    help="Metric lookback window (overrides config metric_window).",
)
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format.",
)
@click.option(
    "--breakdown/--no-breakdown",
    default=True,
    show_default=True,
    help="Show per-resource breakdown tables below the fleet overview.",
)
@_region_option
def metrics(
    services: tuple[str, ...],
    window: str | None,
    config_path: str | None,
    output: str,
    breakdown: bool,
    regions: tuple[str, ...],
) -> None:
    """Show CloudWatch utilization metrics for AWS resources.

    Fetches per-resource and fleet-aggregate metrics for the selected services
    and classifies them as HEALTHY / WARNING / CRITICAL.

    Windows: 1d, 3d, 7d (default), 2w, 1m, 1q
    """
    cfg = load_config(config_path)

    if not services:
        effective_services = cfg.metrics_services
    elif "all" in services:
        effective_services = SUPPORTED_SERVICES
    else:
        effective_services = list(services)

    effective_window = window or cfg.metric_window

    scanned = _resolve_regions(regions, cfg)
    data_gaps: list[str] = []
    summaries = _gather_metrics(scanned, effective_services, effective_window, cfg, data_gaps)

    render_metrics(
        summaries, effective_window, effective_services, output, breakdown, data_gaps, scanned
    )
    if data_gaps and not summaries:
        # Nothing could be read: a script must not take this for a healthy fleet.
        sys.exit(1)


def _gather_metrics(
    regions: list[str], services: list[str], window: str, cfg: Config, data_gaps: list[str]
) -> list[MetricSummary]:
    """Fetch and classify CloudWatch metrics. Services that fail go to `data_gaps`."""
    metrics, warnings = collect_metrics(regions, services, window)
    classify_metrics(metrics, cfg.metric_thresholds)
    data_gaps.extend(warnings)
    return metrics


def _gather_recommendations(
    regions: list[str],
    metrics: list[MetricSummary],
    service_costs: dict[str, float],
    start: date,
    end: date,
    cfg: Config,
    data_gaps: list[str],
) -> list[Recommendation]:
    """Fetch the recommendation inputs and run the heuristics.

    Shared by `recommendations` and `analyze`. Sources that fail go to `data_gaps`.
    """
    collector = RecommendationsCollector(regions)
    recs = analyze_recommendations(
        metrics=metrics,
        service_costs=service_costs,
        unattached_volumes=collector.get_unattached_volumes(),
        rightsizing=collector.get_rightsizing_recommendations(),
        thresholds=cfg.recommendation_thresholds,
        ri_utilization=collector.get_ri_utilization(start.isoformat(), end.isoformat()),
        sp_utilization=collector.get_sp_utilization(start.isoformat(), end.isoformat()),
        ri_purchase_recs=collector.get_ri_purchase_recommendations(),
        sp_purchase_recs=collector.get_sp_purchase_recommendations(),
        volume_prices=cfg.volume_prices,
    )
    data_gaps.extend(collector.warnings)
    return recs


def _build_service_costs(
    raw_costs: list[ServiceCost], ec2_other_usage: dict[str, float]
) -> dict[str, float]:
    """Aggregate CE costs into spend pools keyed by CloudWatch display name.

    The pools do not overlap: every dollar belongs to at most one of them, so
    the per-resource savings estimates of all pools together stay within the
    bill. EBS volumes and NAT gateways get their own pools from the usage
    types of "EC2 - Other" instead of borrowing the EC2 instance spend.
    """
    costs: dict[str, float] = {}
    for sc in raw_costs:
        key = _CE_SERVICE_TO_KEY.get(sc.service)
        if key:
            costs[key] = costs.get(key, 0.0) + sc.cost
    for usage_type, cost in ec2_other_usage.items():
        for marker, key in _EC2_OTHER_USAGE_TO_KEY.items():
            if marker in usage_type:
                costs[key] = costs.get(key, 0.0) + cost
    return costs


@main.command()
@click.option(
    "--service",
    "services",
    multiple=True,
    type=click.Choice([*SUPPORTED_SERVICES, "all"]),
    help=(
        "Services to check. Repeat for multiple (e.g. --service ec2 --service rds). "
        "Defaults to all supported services. Use 'all' explicitly for the same."
    ),
)
@click.option(
    "--window",
    type=click.Choice(["1d", "3d", "7d", "2w", "1m", "1q"]),
    default=None,
    help="CloudWatch lookback window for utilization metrics (overrides config metric_window).",
)
@click.option(
    "--min-severity",
    type=click.Choice(["LOW", "MEDIUM", "HIGH"]),
    default="LOW",
    show_default=True,
    help="Minimum severity level to include in output.",
)
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format.",
)
@_region_option
def recommendations(
    services: tuple[str, ...],
    window: str | None,
    min_severity: str,
    config_path: str | None,
    output: str,
    regions: tuple[str, ...],
) -> None:
    """Surface cost optimization recommendations using heuristic analysis.

    Combines CloudWatch utilization metrics with Cost Explorer spend data to
    identify idle resources, rightsizing candidates, and infrastructure waste.
    Results are sorted by estimated monthly savings (highest first).

    A source that cannot be read (CloudWatch for one service, rightsizing,
    Savings Plans, ...) is listed under "Incomplete data"; the other checks
    still run.
    """
    cfg = load_config(config_path)
    today = _utc_today()

    effective_services = (
        SUPPORTED_SERVICES if not services or "all" in services else list(services)
    )
    effective_window = window or cfg.metric_window

    # Fetch 30-day CE service costs for savings estimates.
    cost_collector = CostExplorerCollector(excluded_services=cfg.excluded_services)
    cost_end = today
    cost_start = today - timedelta(days=30)
    raw_costs = cost_collector.get_service_costs(cost_start, cost_end)
    service_costs = _build_service_costs(
        raw_costs, cost_collector.get_usage_type_costs(cost_start, cost_end, _EC2_OTHER)
    )
    total_spend = sum(sc.cost for sc in raw_costs)

    scanned = _resolve_regions(regions, cfg)
    data_gaps: list[str] = []
    metrics = _gather_metrics(scanned, effective_services, effective_window, cfg, data_gaps)
    # Metric-based checks count as skipped only when CloudWatch gave nothing at all.
    metrics_available = bool(metrics) or not data_gaps
    recs = _gather_recommendations(
        scanned, metrics, service_costs, cost_start, cost_end, cfg, data_gaps
    )

    min_sev = Severity(min_severity)
    filtered = [r for r in recs if SEVERITY_RANK[r.severity] >= SEVERITY_RANK[min_sev]]

    render_recommendations(
        filtered, output, metrics_available, data_gaps, scanned, total_spend
    )


@main.command()
@click.option("--days", default=None, type=int, help="Lookback window in days (overrides config).")
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format.",
)
def tags(days: int | None, config_path: str | None, output: str) -> None:
    """Audit cost allocation tag coverage across AWS services.

    For each tag key in required_tags (config.yaml), shows what percentage of
    spend per service has no value for that tag. Tags must be activated as cost
    allocation tags in the AWS Billing console before CE can group costs by them.

    Example config.yaml:
      required_tags:
        - Environment
        - Team
        - CostCenter
    """
    cfg = load_config(config_path)

    if not cfg.required_tags:
        raise click.UsageError(
            "No required tags configured.\n"
            "Set 'required_tags' in config.yaml, for example:\n"
            "  required_tags:\n    - Environment\n    - Team"
        )

    lookback = days if days is not None else cfg.lookback_days
    current_start, end, _ = _date_range(_utc_today(), lookback)

    collector = TagsCollector()
    raw = collector.get_untagged_costs(
        cfg.required_tags, current_start.isoformat(), end.isoformat()
    )
    coverages = analyze_tag_coverage(raw)
    render_tags(coverages, output)


@main.command()
@click.option(
    "--mode",
    type=click.Choice(["wow", "mom", "rolling"]),
    default="rolling",
    show_default=True,
    help="Comparison mode: week-over-week, month-over-month, or rolling baseline.",
)
@click.option(
    "--min-severity",
    type=click.Choice(["LOW", "MEDIUM", "HIGH"]),
    default="MEDIUM",
    show_default=True,
    help="Minimum anomaly severity to investigate.",
)
@click.option(
    "--max-events",
    default=10,
    show_default=True,
    type=int,
    help="Maximum CloudTrail events to show per anomaly.",
)
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format.",
)
@_region_option
def correlate(
    mode: str,
    min_severity: str,
    max_events: int,
    config_path: str | None,
    output: str,
    regions: tuple[str, ...],
) -> None:
    """Detect cost anomalies and show the infrastructure changes that may explain them.

    Runs the same anomaly detection as the `alerts` command, then for each
    anomaly at or above min-severity, queries CloudTrail for cost-affecting
    events (RunInstances, CreateDBInstance, etc.) in the same time window.

    Requires CloudTrail management events to be enabled. Only covers the last
    90 days (CloudTrail LookupEvents limit).
    """
    cfg = load_config(config_path)
    today = _utc_today()
    cost_collector = CostExplorerCollector(excluded_services=cfg.excluded_services)

    trends = _compute_alert_trends(
        mode, today, cost_collector, cfg.severity_thresholds, cfg.baseline_window_weeks
    )

    min_sev = Severity(min_severity)
    filtered = [t for t in trends if SEVERITY_RANK[t.severity] >= SEVERITY_RANK[min_sev]]

    # CloudTrail window mirrors the current anomaly window.
    if mode == "mom":
        ct_start = today - timedelta(days=30)
    else:  # wow and rolling both use a 7-day current window
        ct_start = today - timedelta(days=7)
    ct_end = today

    # CloudTrail is regional: look the events up in every scanned region.
    scanned = _resolve_regions(regions, cfg)
    ct_collectors = [CloudTrailCollector(region) for region in scanned]
    events_by_service: dict[str, list] = {}
    for trend in filtered:
        events = [
            event
            for ct_collector in ct_collectors
            for event in ct_collector.get_cost_events(trend.service, ct_start, ct_end, max_events)
        ]
        events.sort(key=lambda event: event.event_time, reverse=True)
        events_by_service[trend.service] = events[:max_events]
    data_gaps = [line for ct_collector in ct_collectors for line in ct_collector.warnings]

    correlated = correlate_changes(filtered, events_by_service, ct_start, ct_end)
    render_correlate(correlated, mode, min_severity, output, data_gaps, scanned)

@main.command()
@click.option(
    "--model",
    default=None,
    help=f"Claude model ID. Required if llm.model is not set in config. Current IDs: {_MODELS_URL}",
)
@click.option("--days", default=None, type=int, help="CE lookback in days (overrides config).")
@click.option(
    "--window",
    type=click.Choice(["1d", "3d", "7d", "2w", "1m", "1q"]),
    default=None,
    help="CloudWatch lookback window (overrides config metric_window).",
)
@click.option(
    "--max-tokens",
    default=None,
    type=int,
    help="Maximum tokens for the LLM response (overrides config llm.max_tokens).",
)
@click.option("--config", "config_path", default=None, type=click.Path(), help="Path to config YAML.")
@click.option(
    "--output",
    type=click.Choice(["terminal", "json"]),
    default="terminal",
    show_default=True,
    help="Output format. 'terminal' streams the response; 'json' collects it first.",
)
@_region_option
def analyze(
    model: str | None,
    days: int | None,
    window: str | None,
    max_tokens: int | None,
    config_path: str | None,
    output: str,
    regions: tuple[str, ...],
) -> None:
    """Run all checks and produce an AI-powered cost analysis.

    Collects cost trends, anomalies, CloudWatch utilization, and recommendations,
    then passes the consolidated data to Claude for a natural-language summary
    with prioritized actions.

    Requires ANTHROPIC_API_KEY environment variable and a model configured via
    --model or llm.model in config.yaml.
    """
    cfg = load_config(config_path)

    effective_model = model or cfg.llm_model
    if not effective_model:
        raise click.UsageError(
            "No model configured. Pass --model MODEL or set 'llm:\\n  model: <model-id>' in config.yaml.\n"
            f"Current model IDs: {_MODELS_URL}"
        )

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise click.UsageError(
            "ANTHROPIC_API_KEY environment variable is not set."
        )

    effective_days = days if days is not None else cfg.lookback_days
    effective_window = window or cfg.metric_window
    effective_max_tokens = max_tokens if max_tokens is not None else cfg.llm_max_tokens
    today = _utc_today()

    # ── Cost Explorer data ────────────────────────────────────────────────────
    cost_collector = CostExplorerCollector(excluded_services=cfg.excluded_services)
    current_start, end, prior_start = _date_range(today, effective_days)

    daily_costs = cost_collector.get_daily_costs(current_start, end)
    services_current = cost_collector.get_service_costs(current_start, end)
    services_prior = cost_collector.get_service_costs(prior_start, current_start)

    anomalies = compute_period_delta(services_current, services_prior, cfg.severity_thresholds)
    mtd = compute_mtd(daily_costs, today)
    forecast = forecast_month_end(daily_costs, today)
    currency = daily_costs[0].currency if daily_costs else "USD"

    # ── CloudWatch metrics and recommendations ────────────────────────────────
    # A source that fails is named in `data_gaps`, shown to the user and passed
    # to the model: a missing section must not read as "nothing to report".
    scanned = _resolve_regions(regions, cfg)
    data_gaps: list[str] = []
    summaries = _gather_metrics(scanned, SUPPORTED_SERVICES, effective_window, cfg, data_gaps)
    service_costs = _build_service_costs(
        services_current, cost_collector.get_usage_type_costs(current_start, end, _EC2_OTHER)
    )
    recs = _gather_recommendations(
        scanned, summaries, service_costs, current_start, end, cfg, data_gaps
    )

    # ── Build prompt and call LLM ─────────────────────────────────────────────
    system_prompt, user_prompt = build_prompt(
        anomalies=anomalies,
        summaries=summaries,
        recommendations=recs,
        mtd=mtd,
        forecast=forecast,
        currency=currency,
        lookback_days=effective_days,
        window=effective_window,
        data_gaps=data_gaps,
        regions=scanned,
    )

    render = render_analysis_json if output == "json" else stream_analysis
    render(system_prompt, user_prompt, effective_model, api_key, effective_max_tokens, data_gaps)
