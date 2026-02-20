"""Rolling baseline anomaly detection.

WoW and MoM comparisons use compute_period_delta directly (see cli.py).
This module provides compute_rolling_baseline for the multi-week average mode.
"""
from datetime import date

from aws_cost_optimizer.analyzers.cost_trends import compute_period_delta
from aws_cost_optimizer.models import CostTrend, ServiceCost, SeverityThresholds


def compute_rolling_baseline(
    current: list[ServiceCost],
    prior_weeks: list[list[ServiceCost]],
    thresholds: SeverityThresholds | None = None,
) -> list[CostTrend]:
    """Compare current week's costs to the average of N prior weeks.

    Args:
        current: Service costs for the current 7-day window.
        prior_weeks: One list[ServiceCost] per prior week, ordered most-recent first.
        thresholds: Severity thresholds; defaults to SeverityThresholds().

    Returns:
        CostTrend list where prior_cost is the per-service average across prior weeks.
    """
    thresholds = thresholds or SeverityThresholds()

    if not prior_weeks:
        return compute_period_delta(current, [], thresholds)

    # Aggregate totals per service for each prior week, then average across weeks.
    week_totals: list[dict[str, float]] = []
    for week in prior_weeks:
        totals: dict[str, float] = {}
        for sc in week:
            totals[sc.service] = totals.get(sc.service, 0.0) + sc.cost
        week_totals.append(totals)

    all_services = {svc for totals in week_totals for svc in totals}
    n_weeks = len(prior_weeks)

    # Build synthetic "prior" ServiceCost objects using per-service averages.
    # Use the most-recent prior week's metadata as the reference for period dates.
    ref_by_service = {sc.service: sc for sc in prior_weeks[0]}
    fallback_date = current[0].period_start if current else date.today()
    fallback_currency = current[0].currency if current else "USD"

    averaged_prior: list[ServiceCost] = []
    for service in all_services:
        costs = [totals.get(service, 0.0) for totals in week_totals]
        avg_cost = sum(costs) / n_weeks
        ref = ref_by_service.get(service)
        averaged_prior.append(
            ServiceCost(
                service=service,
                period_start=ref.period_start if ref else fallback_date,
                period_end=ref.period_end if ref else fallback_date,
                cost=avg_cost,
                currency=ref.currency if ref else fallback_currency,
            )
        )

    return compute_period_delta(current, averaged_prior, thresholds)
