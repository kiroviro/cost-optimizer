"""Tags analyzer — compute tag coverage from Cost Explorer data.

Pure functions only — no I/O, no API calls.
"""
from __future__ import annotations

from aws_cost_optimizer.models import ServiceTagGap, TagCoverage


def analyze_tag_coverage(raw: list[dict]) -> list[TagCoverage]:
    """Compute TagCoverage summaries from raw CE tag cost data.

    Args:
        raw: List of dicts from TagsCollector.get_untagged_costs(), one per tag key.

    Returns:
        List of TagCoverage objects sorted by untagged_pct descending (worst coverage
        first). Each TagCoverage contains a by_service breakdown sorted by
        untagged_cost descending.
    """
    coverages: list[TagCoverage] = []

    for item in raw:
        tag_key = item.get("tag_key", "")
        groups = item.get("groups", [])

        # Accumulate per-service totals and untagged costs.
        service_total: dict[str, float] = {}
        service_untagged: dict[str, float] = {}

        for g in groups:
            service = g.get("service", "")
            cost = g.get("cost", 0.0)
            tag_value = g.get("tag_value", "")
            service_total[service] = service_total.get(service, 0.0) + cost
            if tag_value == "":
                service_untagged[service] = service_untagged.get(service, 0.0) + cost

        total_cost = sum(service_total.values())
        total_untagged = sum(service_untagged.values())
        overall_pct = (total_untagged / total_cost * 100) if total_cost > 0 else 0.0

        by_service: list[ServiceTagGap] = []
        for service, total in service_total.items():
            if total == 0:
                continue
            untagged = service_untagged.get(service, 0.0)
            pct = (untagged / total * 100) if total > 0 else 0.0
            by_service.append(ServiceTagGap(
                service=service,
                total_cost=round(total, 2),
                untagged_cost=round(untagged, 2),
                untagged_pct=round(pct, 1),
            ))

        by_service.sort(key=lambda s: -s.untagged_cost)

        coverages.append(TagCoverage(
            tag_key=tag_key,
            total_cost=round(total_cost, 2),
            untagged_cost=round(total_untagged, 2),
            untagged_pct=round(overall_pct, 1),
            by_service=by_service,
        ))

    # Worst coverage first.
    coverages.sort(key=lambda c: -c.untagged_pct)
    return coverages
