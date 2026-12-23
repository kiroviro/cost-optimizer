"""CLI tests — collectors are replaced by fakes, no AWS calls."""
import pytest

from aws_cost_optimizer import cli
from tests.helpers import make_service


class TestBuildServiceCosts:
    @pytest.mark.parametrize(
        ("ce_name", "key"),
        [
            ("Amazon Elastic Compute Cloud - Compute", "EC2"),
            ("Amazon Relational Database Service", "RDS"),
            ("AWS Lambda", "Lambda"),
            ("Amazon Elastic Load Balancing", "ALB"),
            ("Amazon Elastic Container Service for Kubernetes", "EKS"),
            ("Amazon Elastic Kubernetes Service", "EKS"),
            ("Amazon Simple Storage Service", "S3"),
            ("Amazon CloudFront", "CloudFront"),
        ],
    )
    def test_maps_cost_explorer_service_name(self, ce_name, key):
        costs = cli._build_service_costs([make_service(ce_name, 300.0)])
        assert costs[key] == 300.0

    def test_unknown_service_is_ignored(self):
        assert "EC2" not in cli._build_service_costs([make_service("Amazon EC2", 300.0)])
