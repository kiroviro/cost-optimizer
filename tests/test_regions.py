"""Which regions the regional collectors scan."""
from unittest.mock import MagicMock, patch

import pytest

from aws_cost_optimizer.collectors.regions import resolve_regions


@pytest.fixture(autouse=True)
def no_local_profile(monkeypatch):
    """Keep the developer's own profile and region out of the tests."""
    for name in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/config")


@pytest.mark.parametrize(
    ("requested", "configured", "session_region", "expected"),
    [
        # The command line wins over the config file.
        (["eu-west-1"], ["us-west-2"], "ap-south-1", ["eu-west-1"]),
        # The config file wins over the session; duplicates are dropped, order kept.
        ([], ["us-west-2", "eu-west-1", "us-west-2"], "ap-south-1", ["us-west-2", "eu-west-1"]),
        # Nothing chosen: the region of the session.
        ([], [], "eu-central-1", ["eu-central-1"]),
        # Nothing chosen and no session region: us-east-1.
        ([], [], None, ["us-east-1"]),
    ],
)
def test_resolve_regions(monkeypatch, requested, configured, session_region, expected):
    if session_region:
        monkeypatch.setenv("AWS_DEFAULT_REGION", session_region)
    assert resolve_regions(requested, configured) == expected


@pytest.mark.parametrize(("requested", "configured"), [(["all"], []), ([], ["all"])])
def test_all_means_every_region_enabled_for_the_account(requested, configured):
    ec2 = MagicMock()
    ec2.describe_regions.return_value = {
        "Regions": [{"RegionName": "us-east-1"}, {"RegionName": "eu-central-1"}]
    }
    with patch("boto3.client", return_value=ec2):
        assert resolve_regions(requested, configured) == ["eu-central-1", "us-east-1"]
    # Without AllRegions the API lists only the regions enabled for the account.
    ec2.describe_regions.assert_called_once_with()
