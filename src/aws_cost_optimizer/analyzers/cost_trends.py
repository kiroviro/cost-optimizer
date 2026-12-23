import calendar
from datetime import date

from aws_cost_optimizer.models import (
    CostTrend,
    DailyCost,
    ServiceCost,
    SeverityThresholds,
    classify_severity,
)


def _aggregate_by_service(costs: list[ServiceCost]) -> dict[str, float]:
    """Sum costs per service name, handling multiple records for the same service."""
    totals: dict[str, float] = {}
    for sc in costs:
        totals[sc.service] = totals.get(sc.service, 0.0) + sc.cost
    return totals


def compute_mtd(daily_costs: list[DailyCost], today: date) -> float:
    """Sum costs from the first of the current month through yesterday.

    `today` is still running and Cost Explorer has only part of it, so it is
    left out. On the first of the month the result is therefore 0.
    """
    month_start = today.replace(day=1)
    return sum(dc.total_cost for dc in daily_costs if month_start <= dc.date < today)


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
    prior_by_service = _aggregate_by_service(services_prior)
    current_by_service = _aggregate_by_service(services_current)

    trends: list[CostTrend] = []
    for service, current_cost in current_by_service.items():
        prior_cost = prior_by_service.get(service, 0.0)
        if prior_cost <= 0.0:
            # New service or negligible prior spend — treat as 100% growth for display
            delta_pct = 100.0 if current_cost > 0 else 0.0
        else:
            delta_pct = ((current_cost - prior_cost) / prior_cost) * 100.0

        severity = classify_severity(delta_pct, current_cost - prior_cost, thresholds)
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


def forecast_month_end(daily_costs: list[DailyCost], today: date) -> float | None:
    """Linear extrapolation of MTD spend to end-of-month.

    Uses full days only: `today` is still running, so the average is taken
    over the days from the first of the month through yesterday.
    Returns None if there are fewer than 2 full days of data this month.
    """
    month_start = today.replace(day=1)
    days_in_month = calendar.monthrange(today.year, today.month)[1]

    mtd_costs = [dc for dc in daily_costs if month_start <= dc.date < today]
    if len(mtd_costs) < 2:
        return None

    full_days_elapsed = (today - month_start).days
    mtd_total = sum(dc.total_cost for dc in mtd_costs)
    daily_avg = mtd_total / full_days_elapsed
    return daily_avg * days_in_month
