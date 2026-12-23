"""Shared test helpers."""
from datetime import date

from botocore.exceptions import ClientError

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


def client_error(code: str, operation: str = "Operation") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"{code} raised by test"}}, operation)
