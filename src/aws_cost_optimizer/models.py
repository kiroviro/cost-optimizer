from dataclasses import dataclass
from datetime import date
from enum import Enum


class Severity(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


# Ascending rank used for severity comparisons and filtering.
SEVERITY_RANK: dict["Severity", int] = {Severity.LOW: 0, Severity.MEDIUM: 1, Severity.HIGH: 2}


@dataclass
class SeverityThresholds:
    """Thresholds for classifying cost anomaly severity.

    A service hits a severity level if *either* the % change OR the absolute
    dollar change meets the threshold — whichever dimension is higher wins.
    Only upward cost movements (delta_dollars > 0) can be MEDIUM or HIGH.
    """
    medium_pct: float = 20.0
    high_pct: float = 50.0
    medium_dollars: float = 500.0
    high_dollars: float = 2000.0


def classify_severity(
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
    severity: Severity
