"""Shared test helpers."""
from datetime import date

from aws_cost_optimizer.models import ServiceCost


def make_service(
    service: str,
    cost: float,
    start: str = "2026-02-01",
    end: str = "2026-02-08",
) -> ServiceCost:
    return ServiceCost(
        service=service,
        period_start=date.fromisoformat(start),
        period_end=date.fromisoformat(end),
        cost=cost,
        currency="USD",
    )
