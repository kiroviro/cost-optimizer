"""Which AWS regions the regional collectors scan.

Cost Explorer is global and is not affected. CloudWatch, EC2 and CloudTrail
are regional: a resource is only seen if its region is scanned.
"""
import boto3

DEFAULT_REGION = "us-east-1"
ALL_REGIONS = "all"


def default_region() -> str:
    """The region of the AWS session (AWS_DEFAULT_REGION or the profile), else us-east-1."""
    return boto3.session.Session().region_name or DEFAULT_REGION


def enabled_regions() -> list[str]:
    """Every region enabled for the account, sorted by name."""
    ec2 = boto3.client("ec2", region_name=default_region())
    # Without AllRegions the API lists only the regions enabled for the account.
    return sorted(region["RegionName"] for region in ec2.describe_regions()["Regions"])


def resolve_regions(requested: list[str], configured: list[str]) -> list[str]:
    """Regions to scan: the command line first, then the config file, then the session.

    The value "all" stands for every region enabled for the account.
    """
    chosen = requested or configured
    if ALL_REGIONS in chosen:
        return enabled_regions()
    if not chosen:
        return [default_region()]
    return list(dict.fromkeys(chosen))
