"""Tests for the terminal and JSON renderers — output is captured, no AWS calls."""
import io
import json
from contextlib import redirect_stdout

import pytest

from aws_cost_optimizer.models import Recommendation, Severity
from aws_cost_optimizer.reporters.terminal import render_recommendations

REGIONS = ["eu-central-1", "us-west-2"]


def _printed(render, *args, **kwargs) -> str:
    printed = io.StringIO()
    with redirect_stdout(printed):
        render(*args, **kwargs)
    return printed.getvalue()


def _recommendation(savings: float = 120.0, region: str | None = "eu-central-1") -> Recommendation:
    return Recommendation(
        resource_id="vol-1",
        service="EBS",
        heuristic="unattached_ebs",
        title="Unattached EBS volume",
        detail="100 GiB gp3",
        estimated_savings=savings,
        severity=Severity.MEDIUM,
        region=region,
    )


class TestRecommendationRegions:
    def test_terminal_names_scanned_regions_and_the_region_of_each_finding(self):
        text = _printed(render_recommendations, [_recommendation()], "terminal", regions=REGIONS)
        assert "Regions scanned: eu-central-1, us-west-2" in text
        assert text.count("eu-central-1") >= 2

    def test_json_carries_regions(self):
        text = _printed(render_recommendations, [_recommendation()], "json", regions=REGIONS)
        document = json.loads(text)
        assert document["regions"] == REGIONS
        assert document["recommendations"][0]["region"] == "eu-central-1"

    @pytest.mark.parametrize("region", [None, "eu-central-1"])
    def test_terminal_renders_with_or_without_a_region(self, region):
        text = _printed(render_recommendations, [_recommendation(region=region)], "terminal")
        assert "Unattached EBS volume" in text
