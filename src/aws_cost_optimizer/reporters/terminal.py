import json

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from aws_cost_optimizer.analyzers.recommendations import total_estimated_savings
from aws_cost_optimizer.models import (
    METRIC_STATUS_RANK,
    SEVERITY_RANK,
    ChangeEvent,
    CorrelatedAnomaly,
    CostTrend,
    DailyCost,
    MetricStatus,
    MetricSummary,
    Recommendation,
    ServiceTagGap,
    Severity,
    TagCoverage,
)

console = Console()

_SEVERITY_STYLES: dict[Severity, tuple[str, str]] = {
    Severity.HIGH: ("HIGH", "bold red"),
    Severity.MEDIUM: ("MED", "yellow"),
    Severity.LOW: ("LOW", "dim"),
}


def render_data_gaps(data_gaps: list[str] | None) -> None:
    """Name the sources that failed, so missing data is not read as a clean result."""
    if not data_gaps:
        return
    console.print(
        "[bold yellow]⚠ Incomplete data — these sources could not be read:[/bold yellow]"
    )
    for gap in data_gaps:
        console.print(f"  [yellow]•[/yellow] {escape(gap)}")
    console.print()


def _render_regions(regions: list[str] | None) -> None:
    """Say which regions were scanned: resources elsewhere are not in the output."""
    if regions:
        console.print(f"[dim]Regions scanned: {', '.join(regions)}[/dim]")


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


def _badge(value: Severity | MetricStatus, style_map: dict) -> Text:
    label, style = style_map[value]
    return Text(label, style=style)


def _severity_badge(severity: Severity) -> Text:
    return _badge(severity, _SEVERITY_STYLES)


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
        key=lambda t: (-SEVERITY_RANK[t.severity], -t.current_cost),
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


# ---------------------------------------------------------------------------
# Metrics (CloudWatch)
# ---------------------------------------------------------------------------

_STATUS_STYLES: dict[MetricStatus, tuple[str, str]] = {
    MetricStatus.CRITICAL: ("CRIT", "bold red"),
    MetricStatus.WARNING: ("WARN", "yellow"),
    MetricStatus.HEALTHY: ("OK", "green"),
}


def _status_badge(status: MetricStatus) -> Text:
    return _badge(status, _STATUS_STYLES)


def _fmt_metric(value: float, unit: str) -> str:
    if unit == "Percent":
        return f"{value:.1f}%"
    if unit == "Bytes":
        return _fmt_bytes(value)
    if unit == "Milliseconds":
        return f"{value:.0f} ms"
    if unit == "Count/Second":
        return f"{value:.2f}/s"
    if unit == "Seconds":
        return f"{value:.3f} s"
    if unit == "Count":
        return f"{value:,.0f}"
    return f"{value:.2f}"


def _fmt_bytes(b: float) -> str:
    for suffix in ("B", "KB", "MB", "GB", "TB"):
        if abs(b) < 1024:
            return f"{b:.1f} {suffix}"
        b /= 1024
    return f"{b:.1f} PB"


def render_metrics(
    summaries: list[MetricSummary],
    window: str,
    services: list[str],
    output_format: str = "terminal",
    show_breakdown: bool = True,
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
) -> None:
    if output_format == "json":
        _render_metrics_json(summaries, window, services, data_gaps, regions)
        return
    _render_regions(regions)
    _render_metrics_terminal(summaries, window, services, show_breakdown, bool(data_gaps))
    render_data_gaps(data_gaps)


def _render_metrics_terminal(
    summaries: list[MetricSummary],
    window: str,
    services: list[str],
    show_breakdown: bool,
    incomplete: bool = False,
) -> None:
    fleet = [s for s in summaries if s.resource_id is None]
    per_resource = [s for s in summaries if s.resource_id is not None]

    # Fleet overview table
    table = Table(
        title=f"Fleet Overview  (window: {window})",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Service", style="cyan", no_wrap=True)
    table.add_column("Metric", no_wrap=True)
    table.add_column("Avg", justify="right")
    table.add_column("Max", justify="right")
    table.add_column("Min", justify="right")
    table.add_column("Status", justify="center")

    for s in sorted(fleet, key=lambda x: (x.service, x.metric_name)):
        table.add_row(
            s.service,
            s.metric_name,
            _fmt_metric(s.avg, s.unit),
            _fmt_metric(s.max, s.unit),
            _fmt_metric(s.min, s.unit),
            _status_badge(s.status),
        )

    console.print(table)

    critical = sum(1 for s in fleet if s.status == MetricStatus.CRITICAL)
    warning = sum(1 for s in fleet if s.status == MetricStatus.WARNING)
    if critical or warning:
        console.print(
            f"[bold red]{critical} CRITICAL[/bold red]  "
            f"[yellow]{warning} WARNING[/yellow] — "
            "review resource sizing or recent deployments.\n"
        )
    elif incomplete:
        console.print("No CRITICAL or WARNING metric among those that could be read.\n")
    else:
        console.print("[green]✓ All fleet metrics within healthy thresholds.[/green]\n")

    if not show_breakdown or not per_resource:
        return

    # Per-resource breakdown, grouped by service
    by_service: dict[str, list[MetricSummary]] = {}
    for s in per_resource:
        by_service.setdefault(s.service, []).append(s)

    for svc, items in sorted(by_service.items()):
        # Pivot: resource_id → metric_name → MetricSummary
        # A resource is region + id: names repeat across regions.
        by_resource: dict[tuple[str, str], dict[str, MetricSummary]] = {}
        for item in items:
            key = (item.region or "", item.resource_id or "")
            by_resource.setdefault(key, {})[item.metric_name] = item
        # Preserve metric column order (dict.fromkeys deduplicates while keeping insertion order).
        metrics_seen = list(dict.fromkeys(item.metric_name for item in items))

        breakdown_table = Table(
            title=f"{svc} — Per-Resource Breakdown",
            show_header=True,
            header_style="bold magenta",
        )
        breakdown_table.add_column("Resource", style="cyan", no_wrap=True)
        breakdown_table.add_column("Region", no_wrap=True)
        for mname in metrics_seen:
            breakdown_table.add_column(mname, justify="right")
        breakdown_table.add_column("Status", justify="center")

        for (region, rid), metric_map in sorted(by_resource.items()):
            # Display as "name (id)" when name differs from id
            first = next(iter(metric_map.values()))
            label = (
                f"{first.resource_name} ({rid})"
                if first.resource_name and first.resource_name != rid
                else rid
            )
            row_status = max(
                (m.status for m in metric_map.values()),
                key=lambda st: METRIC_STATUS_RANK[st],
            )
            cells: list[str | Text] = [label, region or "—"]
            for mname in metrics_seen:
                m = metric_map.get(mname)
                cells.append(_fmt_metric(m.avg, m.unit) if m else "—")
            cells.append(_status_badge(row_status))
            breakdown_table.add_row(*cells)

        console.print(breakdown_table)
        console.print()


# ---------------------------------------------------------------------------
# Recommendations
# ---------------------------------------------------------------------------

def render_recommendations(
    recommendations: list[Recommendation],
    output_format: str = "terminal",
    metrics_available: bool = True,
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
    total_spend: float | None = None,
) -> None:
    """Render recommendations. `total_spend` caps the summed savings estimate."""
    total = total_estimated_savings(recommendations, total_spend)
    if output_format == "json":
        _render_recommendations_json(
            recommendations, metrics_available, data_gaps, regions, total
        )
        return
    _render_regions(regions)
    _render_recommendations_terminal(recommendations, metrics_available, bool(data_gaps), total)
    render_data_gaps(data_gaps)


def _render_recommendations_terminal(
    recommendations: list[Recommendation],
    metrics_available: bool,
    incomplete: bool = False,
    total: float = 0.0,
) -> None:
    if not metrics_available:
        console.print(
            "[yellow]⚠ CloudWatch metrics unavailable — metric-based checks skipped.[/yellow]\n"
        )

    table = Table(
        title="Cost Optimization Recommendations",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Service", style="cyan", no_wrap=True)
    table.add_column("Resource", no_wrap=True)
    table.add_column("Region", no_wrap=True)
    table.add_column("Finding", no_wrap=True)
    table.add_column("Est. Savings/mo", justify="right")
    table.add_column("Severity", justify="center")

    for rec in recommendations:
        label = (
            f"{rec.resource_name} ({rec.resource_id})"
            if rec.resource_name and rec.resource_name != rec.resource_id
            else rec.resource_id
        )
        table.add_row(
            rec.service,
            label,
            rec.region or "—",
            rec.title,
            _fmt_cost(rec.estimated_savings) if rec.estimated_savings > 0 else "—",
            _severity_badge(rec.severity),
        )

    console.print(table)

    if not recommendations and incomplete:
        console.print("No recommendations from the sources that could be read.\n")
        return
    if not recommendations:
        console.print(
            "[green]✓ No recommendations found — your infrastructure looks well-optimized.[/green]\n"
        )
        return

    # The estimates overlap; `total` is already capped at the account's spend.
    capped = total < sum(r.estimated_savings for r in recommendations)
    high_count = sum(1 for r in recommendations if r.severity == Severity.HIGH)
    med_count = sum(1 for r in recommendations if r.severity == Severity.MEDIUM)

    sev_parts = []
    if high_count:
        sev_parts.append(f"[bold red]{high_count} HIGH[/bold red]")
    if med_count:
        sev_parts.append(f"[yellow]{med_count} MEDIUM[/yellow]")
    sev_prefix = "  ".join(sev_parts) + " — " if sev_parts else ""

    console.print(
        f"{sev_prefix}[bold]{len(recommendations)} recommendation(s)[/bold] "
        f"with up to [bold green]{_fmt_cost(total)}[/bold green]/month in potential savings"
        f"{' (capped at total spend: the estimates overlap)' if capped else ''}.\n"
    )

    for rec in recommendations:
        label = rec.resource_name or rec.resource_id
        console.print(f"  [cyan]{rec.service}/{label}[/cyan]: {rec.detail}")
    console.print()


def _render_recommendations_json(
    recommendations: list[Recommendation],
    metrics_available: bool,
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
    total: float = 0.0,
) -> None:
    def _to_dict(r: Recommendation) -> dict:
        return {
            "resource_id": r.resource_id,
            "resource_name": r.resource_name,
            "region": r.region,
            "service": r.service,
            "heuristic": r.heuristic,
            "title": r.title,
            "detail": r.detail,
            "estimated_savings": r.estimated_savings,
            "severity": r.severity.value,
        }

    print(json.dumps({
        "schema_version": 1,
        "regions": regions or [],
        "metrics_available": metrics_available,
        "estimated_savings_total": total,
        "recommendations": [_to_dict(r) for r in recommendations],
        "data_gaps": data_gaps or [],
    }, indent=2))


def _render_metrics_json(
    summaries: list[MetricSummary],
    window: str,
    services: list[str],
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
) -> None:
    def _to_dict(s: MetricSummary) -> dict:
        return {
            "service": s.service,
            "metric_name": s.metric_name,
            "unit": s.unit,
            "avg": s.avg,
            "max": s.max,
            "min": s.min,
            "resource_id": s.resource_id,
            "resource_name": s.resource_name,
            "region": s.region,
            "status": s.status.value,
        }

    print(json.dumps({
        "schema_version": 1,
        "window": window,
        "services": services,
        "regions": regions or [],
        "fleet": [_to_dict(s) for s in summaries if s.resource_id is None],
        "resources": [_to_dict(s) for s in summaries if s.resource_id is not None],
        "data_gaps": data_gaps or [],
    }, indent=2))


# ---------------------------------------------------------------------------
# Tag coverage
# ---------------------------------------------------------------------------

def render_tags(
    coverages: list[TagCoverage],
    output_format: str = "terminal",
    data_gaps: list[str] | None = None,
) -> None:
    if output_format == "json":
        _render_tags_json(coverages, data_gaps)
        return
    _render_tags_terminal(coverages)
    render_data_gaps(data_gaps)


def _fmt_untagged_pct(pct: float) -> Text:
    label = f"{pct:.1f}%"
    if pct >= 50:
        return Text(label, style="bold red")
    if pct >= 20:
        return Text(label, style="yellow")
    if pct > 0:
        return Text(label, style="dim yellow")
    return Text(label, style="green")


def _render_tags_terminal(coverages: list[TagCoverage]) -> None:
    if not coverages:
        console.print(Panel(
            "[dim]No tag coverage data. Check that required_tags is set in config.yaml "
            "and that the tags are activated as cost allocation tags in the AWS Billing console.[/dim]",
            title="[bold cyan]Tag Coverage Audit[/bold cyan]",
            expand=False,
        ))
        return

    for cov in coverages:
        summary = (
            f"[bold]{cov.untagged_pct:.1f}% untagged[/bold] "
            f"({_fmt_cost(cov.untagged_cost)} / {_fmt_cost(cov.total_cost)} total spend)"
        )

        table = Table(show_header=True, header_style="bold magenta", box=None, padding=(0, 1))
        table.add_column("Service", style="cyan", no_wrap=True)
        table.add_column("Total Spend", justify="right")
        table.add_column("Untagged", justify="right")
        table.add_column("Untagged %", justify="right")

        for gap in cov.by_service:
            table.add_row(
                gap.service,
                _fmt_cost(gap.total_cost),
                _fmt_cost(gap.untagged_cost),
                _fmt_untagged_pct(gap.untagged_pct),
            )

        from rich.console import Group as RichGroup
        from rich.text import Text as RichText
        content = RichGroup(RichText(summary), RichText(""), table)

        console.print(Panel(
            content,
            title=f"[bold cyan]Tag Coverage: {cov.tag_key}[/bold cyan]",
            expand=False,
        ))


def _render_tags_json(coverages: list[TagCoverage], data_gaps: list[str] | None = None) -> None:
    def _gap_to_dict(g: ServiceTagGap) -> dict:
        return {
            "service": g.service,
            "total_cost": g.total_cost,
            "untagged_cost": g.untagged_cost,
            "untagged_pct": g.untagged_pct,
        }

    print(json.dumps({
        "schema_version": 1,
        "tag_coverage": [
            {
                "tag_key": c.tag_key,
                "total_cost": c.total_cost,
                "untagged_cost": c.untagged_cost,
                "untagged_pct": c.untagged_pct,
                "by_service": [_gap_to_dict(g) for g in c.by_service],
            }
            for c in coverages
        ],
        "data_gaps": data_gaps or [],
    }, indent=2))


# ---------------------------------------------------------------------------
# Cost / CloudTrail correlation
# ---------------------------------------------------------------------------

def render_correlate(
    correlated: list[CorrelatedAnomaly],
    mode: str,
    min_severity: str,
    output_format: str = "terminal",
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
) -> None:
    if output_format == "json":
        _render_correlate_json(correlated, mode, min_severity, data_gaps, regions)
        return
    _render_regions(regions)
    _render_correlate_terminal(correlated, mode, min_severity)
    render_data_gaps(data_gaps)


def _render_correlate_terminal(
    correlated: list[CorrelatedAnomaly],
    mode: str,
    min_severity: str,
) -> None:
    if not correlated:
        console.print(Panel(
            f"[green]No {min_severity}+ cost anomalies found (mode: {mode}).[/green]",
            title="[bold cyan]Cost Change Correlation[/bold cyan]",
            expand=False,
        ))
        return

    for ca in correlated:
        t = ca.trend
        label, style = _SEVERITY_STYLES[t.severity]
        sign = "+" if t.delta_pct >= 0 else ""
        header = (
            f"[{style}][{label}][/{style}]  {t.service}  "
            f"{_fmt_cost(t.current_cost)} vs {_fmt_cost(t.prior_cost)} prior "
            f"([bold]{sign}{t.delta_pct:.1f}%[/bold])"
        )

        if not ca.events:
            body = Text(
                "No cost-affecting changes found in CloudTrail for this window.",
                style="dim",
            )
        else:
            table = Table(show_header=True, header_style="bold magenta", box=None, padding=(0, 1))
            table.add_column("Time (UTC)", style="dim", no_wrap=True)
            table.add_column("Region", no_wrap=True)
            table.add_column("Event", style="cyan")
            table.add_column("User / Role")
            table.add_column("Resources", style="dim")

            for evt in ca.events:
                table.add_row(
                    evt.event_time.strftime("%Y-%m-%d %H:%M"),
                    evt.region or "—",
                    evt.event_name,
                    evt.username or "—",
                    ", ".join(evt.resources[:3]) or "—",
                )
            body = table  # type: ignore[assignment]

        from rich.console import Group as RichGroup
        from rich.text import Text as RichText
        window_str = f"{ca.window_start} → {ca.window_end}  |  {len(ca.events)} change(s) found"
        content = RichGroup(RichText(header), RichText(f"[dim]{window_str}[/dim]"), RichText(""), body)

        console.print(Panel(
            content,
            title="[bold cyan]Cost Change Correlation[/bold cyan]",
            expand=False,
        ))


def _render_correlate_json(
    correlated: list[CorrelatedAnomaly],
    mode: str,
    min_severity: str,
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
) -> None:
    def _evt_to_dict(e: ChangeEvent) -> dict:
        return {
            "event_time": e.event_time.isoformat(),
            "region": e.region,
            "event_name": e.event_name,
            "username": e.username,
            "resources": e.resources,
        }

    print(json.dumps({
        "schema_version": 1,
        "regions": regions or [],
        "mode": mode,
        "min_severity": min_severity,
        "correlations": [
            {
                "service": ca.trend.service,
                "current_cost": ca.trend.current_cost,
                "prior_cost": ca.trend.prior_cost,
                "delta_pct": ca.trend.delta_pct,
                "severity": ca.trend.severity.value,
                "window_start": ca.window_start.isoformat(),
                "window_end": ca.window_end.isoformat(),
                "events": [_evt_to_dict(e) for e in ca.events],
            }
            for ca in correlated
        ],
        "data_gaps": data_gaps or [],
    }, indent=2))
