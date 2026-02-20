from datetime import date

from aws_cost_optimizer.models import CostTrend, DailyCost, ServiceCost


def compute_mtd(daily_costs: list[DailyCost]) -> float:
    """Sum costs from the first of the current month through today."""
    today = date.today()
    month_start = today.replace(day=1)
    return sum(
        dc.total_cost for dc in daily_costs if dc.date >= month_start
    )


def compute_period_delta(
    services_current: list[ServiceCost],
    services_prior: list[ServiceCost],
    anomaly_threshold_pct: float = 20.0,
) -> list[CostTrend]:
    """Compare current-period service costs against a prior period.

    Services present only in the current period are included with prior_cost=0.
    Services present only in the prior period are omitted (they stopped spending).
    """
    prior_by_service: dict[str, float] = {sc.service: sc.cost for sc in services_prior}
    current_by_service: dict[str, float] = {}
    for sc in services_current:
        current_by_service[sc.service] = current_by_service.get(sc.service, 0.0) + sc.cost

    trends: list[CostTrend] = []
    for service, current_cost in current_by_service.items():
        prior_cost = prior_by_service.get(service, 0.0)
        if prior_cost == 0.0:
            # New service — treat as infinite growth but represent as 100% for display
            delta_pct = 100.0 if current_cost > 0 else 0.0
        else:
            delta_pct = ((current_cost - prior_cost) / prior_cost) * 100.0

        is_spike = delta_pct >= anomaly_threshold_pct
        trends.append(
            CostTrend(
                service=service,
                current_cost=current_cost,
                prior_cost=prior_cost,
                delta_pct=delta_pct,
                is_spike=is_spike,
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
    import calendar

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
