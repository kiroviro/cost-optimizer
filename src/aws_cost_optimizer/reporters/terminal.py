import json
from datetime import date

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from aws_cost_optimizer.models import CostTrend, DailyCost

console = Console()


def _fmt_cost(amount: float, currency: str = "USD") -> str:
    return f"${amount:,.2f}"


def _fmt_delta(delta_pct: float) -> Text:
    sign = "+" if delta_pct >= 0 else ""
    label = f"{sign}{delta_pct:.1f}%"
    if delta_pct >= 20:
        return Text(label, style="bold red")
    elif delta_pct >= 5:
        return Text(label, style="yellow")
    elif delta_pct <= -5:
        return Text(label, style="green")
    return Text(label)


def _spike_marker(is_spike: bool) -> Text:
    return Text("YES", style="bold red") if is_spike else Text("no")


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
        _render_json(daily_costs, top_by_spend, top_by_growth, mtd, forecast)
        return

    _render_overview(mtd, forecast, daily_costs, days)
    _render_top_by_spend(top_by_spend)
    _render_top_movers(top_by_growth)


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
    table.add_column("WoW Δ", justify="right")

    for trend in top_by_spend:
        table.add_row(
            trend.service,
            _fmt_cost(trend.current_cost),
            _fmt_cost(trend.prior_cost),
            _fmt_delta(trend.delta_pct),
        )

    console.print(table)
    console.print(
        "[dim]→ Services above threshold are flagged. Run with --days 7 to narrow to weekly view.[/dim]\n"
    )


def _render_top_movers(top_by_growth: list[CostTrend]) -> None:
    spikes = [t for t in top_by_growth if t.is_spike]
    table = Table(
        title="Top Movers (by % growth)", show_header=True, header_style="bold magenta"
    )
    table.add_column("Service", style="cyan", no_wrap=True)
    table.add_column("Current Cost", justify="right")
    table.add_column("Prior Cost", justify="right")
    table.add_column("Growth %", justify="right")
    table.add_column("Spike?", justify="center")

    for trend in top_by_growth:
        spike_marker = _spike_marker(trend.is_spike)
        table.add_row(
            trend.service,
            _fmt_cost(trend.current_cost),
            _fmt_cost(trend.prior_cost),
            _fmt_delta(trend.delta_pct),
            spike_marker,
        )

    console.print(table)
    if spikes:
        names = ", ".join(t.service for t in spikes[:3])
        console.print(
            f"[bold red]⚠ {len(spikes)} spike(s) detected:[/bold red] {names}. "
            "Investigate recent deployments or config changes.\n"
        )
    else:
        console.print("[green]✓ No cost spikes detected in this period.[/green]\n")


def _render_json(
    daily_costs: list[DailyCost],
    top_by_spend: list[CostTrend],
    top_by_growth: list[CostTrend],
    mtd: float,
    forecast: float | None,
) -> None:
    output = {
        "mtd": mtd,
        "forecast": forecast,
        "top_by_spend": [
            {
                "service": t.service,
                "current_cost": t.current_cost,
                "prior_cost": t.prior_cost,
                "delta_pct": t.delta_pct,
                "is_spike": t.is_spike,
            }
            for t in top_by_spend
        ],
        "top_by_growth": [
            {
                "service": t.service,
                "current_cost": t.current_cost,
                "prior_cost": t.prior_cost,
                "delta_pct": t.delta_pct,
                "is_spike": t.is_spike,
            }
            for t in top_by_growth
        ],
    }
    print(json.dumps(output, indent=2))
