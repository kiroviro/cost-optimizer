# aws-cost-optimizer

A Python CLI tool that connects to AWS Cost Explorer, detects cost anomalies,
correlates them with infrastructure changes, and surfaces prioritized
optimization recommendations. Runs locally and is cron-schedulable.

## Features

| Command | What it does |
|---------|-------------|
| `report` | Spend trends, MTD, top services by spend and WoW growth |
| `alerts` | Detect cost anomalies (WoW, MoM, rolling baseline); CI-friendly exit code |
| `metrics` | CloudWatch utilization for EC2, RDS, Lambda, ALB, EKS, EBS, S3, NAT Gateway, CloudFront |
| `recommendations` | 16 heuristic checks for idle resources, rightsizing, RI/SP optimization |
| `tags` | Cost allocation tag coverage audit per service |
| `correlate` | Pair cost spikes with CloudTrail infrastructure changes |
| `analyze` | AI-powered narrative analysis via Claude (requires Anthropic API key) |

## Requirements

- Python 3.11+
- AWS credentials with at least read access to Cost Explorer, CloudWatch, EC2, and CloudTrail
- Minimum IAM permissions: see [IAM permissions](#iam-permissions)

## Installation

```bash
git clone <repo>
cd aws-cost-optimizer
pip install -e .
```

Copy the example config and edit it for your account:

```bash
cp config.example.yaml config.yaml
```

## Quick start

```bash
# Spend overview for the last 30 days
aws-cost-optimizer report

# Detect cost anomalies (exits non-zero if MEDIUM+ anomalies found)
aws-cost-optimizer alerts --mode wow

# CloudWatch utilization for EC2 and RDS
aws-cost-optimizer metrics --service ec2 --service rds

# All optimization recommendations, sorted by estimated savings
aws-cost-optimizer recommendations

# Tag coverage audit (requires required_tags in config.yaml)
aws-cost-optimizer tags

# Correlate last week's cost spikes with CloudTrail changes
aws-cost-optimizer correlate --mode wow

# AI analysis of everything (requires ANTHROPIC_API_KEY)
export ANTHROPIC_API_KEY=sk-ant-...
aws-cost-optimizer analyze --model claude-sonnet-5-6
```

## Configuration

All settings live in `config.yaml` (gitignored). See `config.example.yaml` for
the full reference with comments. Key settings:

```yaml
lookback_days: 30
top_n_services: 10
excluded_services:
  - Tax
  - Support

# Required for the `tags` command
required_tags:
  - Environment
  - Team
  - CostCenter

# Required for the `analyze` command
llm:
  model: claude-sonnet-5-6
  max_tokens: 2048
```

## Regions

Cost Explorer is global, so `report`, `alerts` and `tags` always cover the whole
account. CloudWatch, EC2 and CloudTrail are regional: `metrics`,
`recommendations`, `correlate` and `analyze` only see resources in the regions
they scan. The regions come from, in this order:

1. `--region REGION` on the command line (repeat it for several regions)
2. `regions:` in `config.yaml`
3. the region of your AWS session (`AWS_DEFAULT_REGION` or the profile), else `us-east-1`

Use `all` (`--region all`, or `regions: [all]`) to scan every region enabled
for the account. Every report names the regions it scanned and the region of
each finding. CloudFront is global and is always read, whatever the regions.

Savings estimates split a service's account-wide spend over the resources
found, so they are most accurate when every region with resources is scanned.

## Commands

### `report`

```
aws-cost-optimizer report [--days N] [--output terminal|json]
```

Shows period total, MTD, month-end forecast, top services by spend, and top
movers by WoW growth.

### `alerts`

```
aws-cost-optimizer alerts [--mode wow|mom|rolling] [--min-severity LOW|MEDIUM|HIGH]
                          [--output terminal|json]
```

Exits with code 1 if any MEDIUM or HIGH anomaly is found — useful in CI pipelines.

Modes:
- `wow` — compare last 7 days to prior 7 days
- `mom` — compare last 30 days to prior 30 days
- `rolling` — compare last 7 days to the average of prior N weeks (`baseline_window_weeks` in config)

### `metrics`

```
aws-cost-optimizer metrics [--service ec2|rds|lambda|alb|eks|ebs|s3|natgateway|cloudfront|all]
                           [--window 1d|3d|7d|2w|1m|1q]
                           [--breakdown/--no-breakdown]
                           [--region REGION ...] [--output terminal|json]
```

Classifies resources as HEALTHY / WARNING / CRITICAL based on utilization
thresholds. Defaults to the services listed in `metrics_services` in config.

### `recommendations`

```
aws-cost-optimizer recommendations [--service ...] [--window ...] [--min-severity LOW|MEDIUM|HIGH]
                                   [--region REGION ...] [--output terminal|json]
```

16 heuristic checks including:
- Idle EC2 instances, oversized EC2 (with CE rightsizing data)
- Idle RDS instances
- Stale / high-error-rate Lambda functions
- Unattached EBS volumes, low-throughput EBS
- Underutilized EKS clusters
- Large S3 buckets without lifecycle policies
- Idle ALBs, high NAT Gateway transfer, high CloudFront error rates
- Underutilized Reserved Instances / Savings Plans
- RI and SP purchase opportunities (from Cost Explorer)

Results are sorted by estimated monthly savings (descending). All thresholds
are configurable in `recommendation_thresholds` in config.yaml.

### `tags`

```
aws-cost-optimizer tags [--days N] [--output terminal|json]
```

For each key in `required_tags`, shows what percentage of spend per service has
no value for that tag. Tags must be activated as **cost allocation tags** in the
[AWS Billing console](https://console.aws.amazon.com/billing/home#/tags) before
Cost Explorer can group costs by them.

### `correlate`

```
aws-cost-optimizer correlate [--mode wow|mom|rolling] [--min-severity MEDIUM|HIGH]
                             [--max-events N] [--region REGION ...] [--output terminal|json]
```

Detects cost anomalies then queries CloudTrail for cost-affecting events
(RunInstances, CreateDBInstance, UpdateFunctionConfiguration, etc.) in the same
time window. Requires CloudTrail management events to be enabled. Covers the
last 90 days only (CloudTrail LookupEvents limit).

### `analyze`

```
aws-cost-optimizer analyze [--model MODEL] [--days N] [--window ...] [--max-tokens N]
                           [--region REGION ...] [--output terminal|json]
```

Runs all checks (CE anomalies, CloudWatch metrics, recommendations) and passes
the consolidated data to Claude for a natural-language report with prioritized
actions.

Requires:
- `ANTHROPIC_API_KEY` environment variable
- `llm.model` in config.yaml, or `--model` flag

## IAM permissions

Minimum policy required:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "ce:GetCostForecast",
        "ce:GetReservationUtilization",
        "ce:GetSavingsPlansUtilization",
        "ce:GetReservationPurchaseRecommendation",
        "ce:GetSavingsPlansPurchaseRecommendation",
        "ce:GetRightsizingRecommendation",
        "ce:GetTags"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:ListMetrics"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeVolumes",
        "ec2:DescribeInstances",
        "ec2:DescribeRegions"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "cloudtrail:LookupEvents"
      ],
      "Resource": "*"
    }
  ]
}
```

## Running tests

```bash
pip install -e ".[dev]"
pytest tests/          # 253 tests, no AWS credentials required
pytest tests/ -v       # verbose output
```

All unit tests are pure logic — no AWS calls, no mocking needed.

## Output formats

Every command supports `--output json` for machine-readable output:

```bash
aws-cost-optimizer alerts --output json | jq '.anomalies[] | select(.severity=="HIGH")'
aws-cost-optimizer recommendations --output json | jq '.recommendations[:5]'
aws-cost-optimizer correlate --output json > correlate_$(date +%F).json
```

## Scheduling with cron

```cron
# Run alerts every morning and page on MEDIUM+ anomalies
0 9 * * 1-5 aws-cost-optimizer alerts --mode rolling --output json >> /var/log/cost-alerts.log

# Weekly recommendations report every Monday
0 8 * * 1 aws-cost-optimizer recommendations --min-severity MEDIUM
```
