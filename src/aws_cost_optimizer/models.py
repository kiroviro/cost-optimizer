from dataclasses import dataclass
from datetime import date


@dataclass
class DailyCost:
    date: date
    total_cost: float
    currency: str


@dataclass
class ServiceCost:
    service: str
    period_start: date
    period_end: date
    cost: float
    currency: str


@dataclass
class CostTrend:
    service: str
    current_cost: float
    prior_cost: float
    delta_pct: float
    is_spike: bool
