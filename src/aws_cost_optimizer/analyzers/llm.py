"""LLM prompt builder for the `analyze` command.

Pure functions only — no I/O, no API calls. Takes structured data from the
other analyzers and formats it into a prompt for Claude.
"""
from __future__ import annotations

from aws_cost_optimizer.models import CostTrend, MetricSummary, Recommendation, Severity


_SYSTEM_PROMPT = """\
You are a senior AWS cost optimization engineer reviewing an account's current \
spending and infrastructure health. You write in clear, direct prose — no fluff, \
no hedging. You always cite specific numbers and service names. You never invent \
data that wasn't provided.\
"""

_USER_TEMPLATE = """\
Analyze the following AWS cost and utilization snapshot and produce a concise report.

Structure your response as:
1. **Executive Summary** (2-3 sentences): overall health and the single most important thing to address.
2. **Top Cost Drivers**: what is driving spend right now, with specific numbers.
3. **Anomalies**: any week-over-week spikes that need immediate attention.
4. **Priority Actions**: the 3-5 highest-impact actions to take this week, ordered by estimated savings or urgency.
5. **Watch List**: anything trending in the wrong direction that isn't critical yet.

Be concise. Skip any section where you have nothing meaningful to add.

---
{sections}
"""


def build_prompt(
    anomalies: list[CostTrend],
    summaries: list[MetricSummary],
    recommendations: list[Recommendation],
    mtd: float,
    forecast: float | None,
    currency: str = "USD",
    lookback_days: int = 30,
    window: str = "7d",
    data_gaps: list[str] | None = None,
    regions: list[str] | None = None,
) -> tuple[str, str]:
    """Return (system_prompt, user_prompt) for the analyze command.

    Each data source becomes a clearly labelled section. Empty sections are
    omitted so the prompt stays concise even if some checks returned no data.
    Sources that failed are listed in their own section, so the model does
    not read a missing section as a clean result.
    """
    sections: list[str] = []

    sections.append(_fmt_cost_overview(mtd, forecast, currency, lookback_days))

    if regions:
        sections.append(_fmt_scope(regions))

    if anomalies:
        sections.append(_fmt_anomalies(anomalies))

    fleet = [s for s in summaries if s.resource_id is None]
    if fleet:
        sections.append(_fmt_metrics(fleet, window))

    if recommendations:
        sections.append(_fmt_recommendations(recommendations))

    if data_gaps:
        sections.append(_fmt_data_gaps(data_gaps))

    user_prompt = _USER_TEMPLATE.format(sections="\n\n".join(sections))
    return _SYSTEM_PROMPT, user_prompt


# ── Section formatters ────────────────────────────────────────────────────────

def _fmt_cost_overview(
    mtd: float, forecast: float | None, currency: str, lookback_days: int
) -> str:
    lines = [f"## SPEND OVERVIEW (last {lookback_days} days, {currency})"]
    lines.append(f"- Month-to-date spend: {currency} {mtd:,.2f}")
    if forecast is not None:
        lines.append(f"- Month-end forecast: {currency} {forecast:,.2f}")
    return "\n".join(lines)


def _fmt_anomalies(anomalies: list[CostTrend]) -> str:
    lines = ["## COST ANOMALIES (week-over-week)"]
    high = [a for a in anomalies if a.severity == Severity.HIGH]
    medium = [a for a in anomalies if a.severity == Severity.MEDIUM]
    low = [a for a in anomalies if a.severity == Severity.LOW]

    for label, group in [("HIGH", high), ("MEDIUM", medium), ("LOW", low)]:
        for a in group:
            sign = "+" if a.delta_pct >= 0 else ""
            lines.append(
                f"- [{label}] {a.service}: ${a.current_cost:,.2f} vs ${a.prior_cost:,.2f} prior "
                f"({sign}{a.delta_pct:.1f}%)"
            )
    return "\n".join(lines)


def _fmt_metrics(fleet: list[MetricSummary], window: str) -> str:
    lines = [f"## CLOUDWATCH UTILIZATION (fleet averages, window: {window})"]
    critical = [s for s in fleet if s.status.value == "CRITICAL"]
    warning = [s for s in fleet if s.status.value == "WARNING"]
    healthy = [s for s in fleet if s.status.value == "HEALTHY"]

    for label, group in [("CRITICAL", critical), ("WARNING", warning), ("HEALTHY", healthy)]:
        for s in group:
            lines.append(
                f"- [{label}] {s.service} / {s.metric_name}: "
                f"avg {s.avg:.1f} {s.unit}, max {s.max:.1f}"
            )
    return "\n".join(lines)


def _fmt_recommendations(recs: list[Recommendation]) -> str:
    lines = [
        "## RECOMMENDATIONS (sorted by estimated monthly savings)",
        "The estimates are upper bounds and can overlap: do not add them up.",
    ]
    for r in recs:
        savings_str = f"~${r.estimated_savings:,.2f}/mo" if r.estimated_savings > 0 else "savings unknown"
        where = f" ({r.region})" if r.region else ""
        lines.append(
            f"- [{r.severity.value}] {r.service} / {r.resource_name or r.resource_id}{where}: "
            f"{r.title} — {r.detail} ({savings_str})"
        )
    return "\n".join(lines)


def _fmt_scope(regions: list[str]) -> str:
    return (
        "## SCOPE\n"
        f"- Utilization and recommendations cover these regions only: {', '.join(regions)}\n"
        "- Spend figures cover the whole account."
    )


def _fmt_data_gaps(data_gaps: list[str]) -> str:
    lines = [
        "## DATA GAPS (sources that could not be read)",
        "The data below is missing from this snapshot. Say so in the report and do "
        "not describe the affected areas as healthy or as having no savings.",
    ]
    lines.extend(f"- {gap}" for gap in data_gaps)
    return "\n".join(lines)
