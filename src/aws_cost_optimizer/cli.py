import sys
from datetime import date, timedelta

import click

from aws_cost_optimizer.analyzers.anomaly import compute_rolling_baseline
from aws_cost_optimizer.analyzers.cost_trends import (
    compute_mtd,
    compute_period_delta,
    forecast_month_end,
    top_movers,
)
from aws_cost_optimizer.collectors.cost_explorer import CostExplorerCollector
from aws_cost_optimizer.config import load_config
from aws_cost_optimizer.models import SEVERITY_RANK, CostTrend, Severity, SeverityThresholds
from aws_cost_optimizer.reporters.terminal import render_alerts, render_report


def _compute_alert_trends(
    mode: str,
    today: date,
    collector: CostExplorerCollector,
    thresholds: SeverityThresholds,
    baseline_window_weeks: int,
) -> list[CostTrend]:
    """Fetch service costs and compute anomaly trends for the requested mode."""
    if mode == "wow":
        end = today + timedelta(days=1)
        current_start = today - timedelta(days=6)
        prior_start = current_start - timedelta(days=7)
        current = collector.get_service_costs(current_start, end, granularity="DAILY")
        prior = collector.get_service_costs(prior_start, current_start, granularity="DAILY")
        return compute_period_delta(current, prior, thresholds)

    if mode == "mom":
        end = today + timedelta(days=1)
        current_start = today - timedelta(days=29)
        prior_start = current_start - timedelta(days=30)
        current = collector.get_service_costs(current_start, end, granularity="DAILY")
        prior = collector.get_service_costs(prior_start, current_start, granularity="DAILY")
        return compute_period_delta(current, prior, thresholds)

    # rolling
    end = today + timedelta(days=1)
    current_start = today - timedelta(days=6)
    current = collector.get_service_costs(current_start, end, granularity="DAILY")
    prior_weeks = []
    for i in range(baseline_window_weeks):
        w_end = current_start - timedelta(days=7 * i)
        w_start = w_end - timedelta(days=7)
        prior_weeks.append(collector.get_service_costs(w_start, w_end, granularity="DAILY"))
    return compute_rolling_baseline(current, prior_weeks, thresholds)


def _date_range(today: date, lookback: int) -> tuple[date, date, date]:
    """Return (current_start, end, prior_start) for the given lookback window.

    Both the current and prior windows are exactly `lookback` days long.
    `end` is exclusive, as required by the Cost Explorer API.
    """
    end = today + timedelta(days=1)
    current_start = today - timedelta(days=lookback - 1)
    prior_start = current_start - timedelta(days=lookback)
    return current_start, end, prior_start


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

    current_start, end, prior_start = _date_range(date.today(), lookback)

    collector = CostExplorerCollector(excluded_services=cfg.excluded_services)

    daily_costs = collector.get_daily_costs(current_start, end)
    services_current = collector.get_service_costs(current_start, end)
    services_prior = collector.get_service_costs(prior_start, current_start)

    trends = compute_period_delta(services_current, services_prior, cfg.severity_thresholds)
    by_spend, by_growth = top_movers(trends, cfg.top_n_services)
    mtd = compute_mtd(daily_costs)
    forecast = forecast_month_end(daily_costs)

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
    today = date.today()
    collector = CostExplorerCollector(excluded_services=cfg.excluded_services)

    trends = _compute_alert_trends(
        mode, today, collector, cfg.severity_thresholds, cfg.baseline_window_weeks
    )

    min_sev = Severity(min_severity)
    filtered = [t for t in trends if SEVERITY_RANK[t.severity] >= SEVERITY_RANK[min_sev]]

    render_alerts(filtered, mode, min_severity, output)

    if any(t.severity in (Severity.MEDIUM, Severity.HIGH) for t in filtered):
        sys.exit(1)
