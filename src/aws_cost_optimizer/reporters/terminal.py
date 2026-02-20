import json
from datetime import date

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from aws_cost_optimizer.models import CostTrend, DailyCost, Severity

console = Console()

_SEVERITY_STYLES: dict[Severity, tuple[str, str]] = {
    Severity.HIGH: ("HIGH", "bold red"),
    Severity.MEDIUM: ("MED", "yellow"),
    Severity.LOW: ("low", "dim"),
}


def _fmt_cost(amount: float, currency: str = "USD") -> str:
    return f"${amount:,.2f}"


def _fmt_delta(delta_pct: float) -> Text:
    sign = "+" if delta_pct >= 0 else ""
    label = f"{sign}{delta_pct:.1f}%"
    if delta_pct >= 50:
        return Text(label, style="bold red")
    elif delta_pct >= 20:
        return Text(label, style="red")
    elif delta_pct >= 5:
        return Text(label, style="yellow")
    elif delta_pct <= -5:
        return Text(label, style="green")
    return Text(label)


def _severity_badge(severity: Severity) -> Text:
    label, style = _SEVERITY_STYLES[severity]
    return Text(label, style=style)


def _trend_to_dict(t: CostTrend) -> dict:
    return {
        "service": t.service,
        "current_cost": t.current_cost,
        "prior_cost": t.prior_cost,
        "delta_pct": t.delta_pct,
        "severity": t.severity.value,
    }


def render_report(
    daily_costs: list[DailyCost],
    top_by_spend: list[CostTrend],
    top_by_growth: list[CostTrend],
    mtd: float,
    forecast: float | None,
    days: int,
    output_format: str = "terminal",
) -> None:
    if output_format == "json":
        _render_report_json(daily_costs, top_by_spend, top_by_growth, mtd, forecast)
        return

    _render_overview(mtd, forecast, daily_costs, days)
    _render_top_by_spend(top_by_spend)
    _render_top_movers(top_by_growth)


def render_alerts(
    trends: list[CostTrend],
    mode: str,
    min_severity: str,
    output_format: str = "terminal",
) -> None:
    if output_format == "json":
        _render_alerts_json(trends, mode, min_severity)
        return

    _render_alerts_terminal(trends, mode, min_severity)


# ---------------------------------------------------------------------------
# Report sections
# ---------------------------------------------------------------------------

def _render_overview(
    mtd: float,
    forecast: float | None,
    daily_costs: list[DailyCost],
    days: int,
) -> None:
    total_period = sum(dc.total_cost for dc in daily_costs)
    currency = daily_costs[0].currency if daily_costs else "USD"

    lines = [
        f"[bold]Period:[/bold] last {days} days",
        f"[bold]Period total:[/bold] {_fmt_cost(total_period, currency)}",
        f"[bold]Month-to-date:[/bold] {_fmt_cost(mtd, currency)}",
    ]
    if forecast is not None:
        lines.append(f"[bold]Month-end forecast:[/bold] {_fmt_cost(forecast, currency)}")

    lines.append(
        "\n[dim]→ Review reserved instance coverage if forecast exceeds budget.[/dim]"
    )

    console.print(
        Panel("\n".join(lines), title="[bold cyan]Spend Overview[/bold cyan]", expand=False)
    )


def _render_top_by_spend(top_by_spend: list[CostTrend]) -> None:
    table = Table(title="Top Services by Spend", show_header=True, header_style="bold magenta")
    table.add_column("Service", style="cyan", no_wrap=True)
    table.add_column("Current Cost", justify="right")
    table.add_column("Prior Cost", justify="right")
    table.add_column("Δ %", justify="right")
    table.add_column("Severity", justify="center")

    for trend in top_by_spend:
        table.add_row(
            trend.service,
            _fmt_cost(trend.current_cost),
            _fmt_cost(trend.prior_cost),
            _fmt_delta(trend.delta_pct),
            _severity_badge(trend.severity),
        )

    console.print(table)
    console.print(
        "[dim]→ Run `alerts` for a dedicated anomaly view. Use --days 7 to narrow to weekly.[/dim]\n"
    )


def _render_top_movers(top_by_growth: list[CostTrend]) -> None:
    anomalies = [t for t in top_by_growth if t.severity in (Severity.MEDIUM, Severity.HIGH)]
    table = Table(
        title="Top Movers (by % growth)", show_header=True, header_style="bold magenta"
    )
    table.add_column("Service", style="cyan", no_wrap=True)
    table.add_column("Current Cost", justify="right")
    table.add_column("Prior Cost", justify="right")
    table.add_column("Growth %", justify="right")
    table.add_column("Severity", justify="center")

    for trend in top_by_growth:
        table.add_row(
            trend.service,
            _fmt_cost(trend.current_cost),
            _fmt_cost(trend.prior_cost),
            _fmt_delta(trend.delta_pct),
            _severity_badge(trend.severity),
        )

    console.print(table)
    if anomalies:
        names = ", ".join(t.service for t in anomalies[:3])
        console.print(
            f"[bold red]⚠ {len(anomalies)} anomaly(s) detected:[/bold red] {names}. "
            "Run `alerts` for details.\n"
        )
    else:
        console.print("[green]✓ No anomalies detected in this period.[/green]\n")


# ---------------------------------------------------------------------------
# Alerts sections
# ---------------------------------------------------------------------------

_MODE_LABELS = {
    "wow": "Week-over-Week",
    "mom": "Month-over-Month",
    "rolling": "Rolling Baseline",
}

_SEVERITY_ORDER = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}


def _render_alerts_terminal(trends: list[CostTrend], mode: str, min_severity: str) -> None:
    mode_label = _MODE_LABELS.get(mode, mode)
    table = Table(
        title=f"Anomalies — {mode_label}  (min severity: {min_severity})",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Service", style="cyan", no_wrap=True)
    table.add_column("Severity", justify="center")
    table.add_column("Current Cost", justify="right")
    table.add_column("Prior / Baseline", justify="right")
    table.add_column("Δ %", justify="right")

    sorted_trends = sorted(
        trends,
        key=lambda t: (_SEVERITY_ORDER[t.severity], -t.current_cost),
    )
    for trend in sorted_trends:
        table.add_row(
            trend.service,
            _severity_badge(trend.severity),
            _fmt_cost(trend.current_cost),
            _fmt_cost(trend.prior_cost),
            _fmt_delta(trend.delta_pct),
        )

    console.print(table)

    high_count = sum(1 for t in trends if t.severity == Severity.HIGH)
    med_count = sum(1 for t in trends if t.severity == Severity.MEDIUM)

    if high_count or med_count:
        console.print(
            f"[bold red]{high_count} HIGH[/bold red]  "
            f"[yellow]{med_count} MEDIUM[/yellow] — "
            "investigate recent deployments or config changes.\n"
        )
    else:
        console.print(
            "[green]✓ No anomalies detected above the minimum severity threshold.[/green]\n"
        )


# ---------------------------------------------------------------------------
# JSON renderers
# ---------------------------------------------------------------------------

def _render_report_json(
    daily_costs: list[DailyCost],
    top_by_spend: list[CostTrend],
    top_by_growth: list[CostTrend],
    mtd: float,
    forecast: float | None,
) -> None:
    sorted_costs = sorted(daily_costs, key=lambda dc: dc.date)
    output = {
        "schema_version": 1,
        "period_start": sorted_costs[0].date.isoformat() if sorted_costs else None,
        "period_end": sorted_costs[-1].date.isoformat() if sorted_costs else None,
        "currency": sorted_costs[0].currency if sorted_costs else "USD",
        "mtd": mtd,
        "forecast": forecast,
        "top_by_spend": [_trend_to_dict(t) for t in top_by_spend],
        "top_by_growth": [_trend_to_dict(t) for t in top_by_growth],
    }
    print(json.dumps(output, indent=2))


def _render_alerts_json(
    trends: list[CostTrend], mode: str, min_severity: str
) -> None:
    output = {
        "schema_version": 1,
        "mode": mode,
        "min_severity": min_severity,
        "anomalies": [_trend_to_dict(t) for t in trends],
    }
    print(json.dumps(output, indent=2))
