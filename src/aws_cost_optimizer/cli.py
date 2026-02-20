from datetime import date, timedelta

import click

from aws_cost_optimizer.analyzers.cost_trends import (
    compute_mtd,
    compute_period_delta,
    forecast_month_end,
    top_movers,
)
from aws_cost_optimizer.collectors.cost_explorer import CostExplorerCollector
from aws_cost_optimizer.config import load_config
from aws_cost_optimizer.reporters.terminal import render_report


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

    trends = compute_period_delta(
        services_current,
        services_prior,
        anomaly_threshold_pct=cfg.anomaly_threshold_pct,
    )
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
