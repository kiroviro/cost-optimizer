import calendar
from datetime import date

from aws_cost_optimizer.models import CostTrend, DailyCost, ServiceCost, Severity, SeverityThresholds


def _classify_severity(
    delta_pct: float, delta_dollars: float, thresholds: SeverityThresholds
) -> Severity:
    """Classify severity using the higher of % change or absolute $ change.

    Only upward cost movements (delta_dollars > 0) can be MEDIUM or HIGH.
    """
    if delta_dollars <= 0:
        return Severity.LOW
    if delta_pct >= thresholds.high_pct or delta_dollars >= thresholds.high_dollars:
        return Severity.HIGH
    if delta_pct >= thresholds.medium_pct or delta_dollars >= thresholds.medium_dollars:
        return Severity.MEDIUM
    return Severity.LOW


def compute_mtd(daily_costs: list[DailyCost]) -> float:
    """Sum costs from the first of the current month through today."""
    today = date.today()
    month_start = today.replace(day=1)
    return sum(dc.total_cost for dc in daily_costs if dc.date >= month_start)


def compute_period_delta(
    services_current: list[ServiceCost],
    services_prior: list[ServiceCost],
    thresholds: SeverityThresholds | None = None,
) -> list[CostTrend]:
    """Compare current-period service costs against a prior period.

    Services present only in the current period are included with prior_cost=0.
    Services present only in the prior period are omitted (they stopped spending).
    """
    thresholds = thresholds or SeverityThresholds()
    prior_by_service: dict[str, float] = {sc.service: sc.cost for sc in services_prior}
    current_by_service: dict[str, float] = {}
    for sc in services_current:
        current_by_service[sc.service] = current_by_service.get(sc.service, 0.0) + sc.cost

    trends: list[CostTrend] = []
    for service, current_cost in current_by_service.items():
        prior_cost = prior_by_service.get(service, 0.0)
        if prior_cost <= 0.0:
            # New service or negligible prior spend — treat as 100% growth for display
            delta_pct = 100.0 if current_cost > 0 else 0.0
        else:
            delta_pct = ((current_cost - prior_cost) / prior_cost) * 100.0

        severity = _classify_severity(delta_pct, current_cost - prior_cost, thresholds)
        trends.append(
            CostTrend(
                service=service,
                current_cost=current_cost,
                prior_cost=prior_cost,
                delta_pct=delta_pct,
                severity=severity,
            )
        )

    return trends


def top_movers(
    trends: list[CostTrend], n: int
) -> tuple[list[CostTrend], list[CostTrend]]:
    """Return (top_by_spend, top_by_growth) — both lists of length up to n."""
    by_spend = sorted(trends, key=lambda t: t.current_cost, reverse=True)[:n]
    by_growth = sorted(trends, key=lambda t: t.delta_pct, reverse=True)[:n]
    return by_spend, by_growth


def forecast_month_end(daily_costs: list[DailyCost]) -> float | None:
    """Linear extrapolation of MTD spend to end-of-month.

    Returns None if there are fewer than 2 data points this month.
    """
    today = date.today()
    month_start = today.replace(day=1)
    days_in_month = calendar.monthrange(today.year, today.month)[1]

    mtd_costs = sorted(
        (dc for dc in daily_costs if dc.date >= month_start), key=lambda dc: dc.date
    )
    if len(mtd_costs) < 2:
        return None

    days_elapsed = (today - month_start).days + 1  # inclusive
    mtd_total = sum(dc.total_cost for dc in mtd_costs)
    daily_avg = mtd_total / days_elapsed
    return daily_avg * days_in_month
