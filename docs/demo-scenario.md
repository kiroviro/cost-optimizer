# Demo Scenario — End-to-End Walkthrough

This is a guided, step-by-step walkthrough using your real AWS account. Each step shows the
exact command to run and what to look for in the output. The data is live — it comes from
your account's Cost Explorer, CloudWatch, and CloudTrail.

**Time to complete:** ~30 minutes
**AWS cost of the demo:** ~$0.08 for one test EBS volume (deleted at the end)

---

## Prerequisites

### 1. Install and configure

```bash
cd aws-cost-optimizer
pip install -e ".[dev]"

# Copy and edit the config
cp config.example.yaml config.yaml
```

Edit `config.yaml` — at minimum set these two fields to match your account:

```yaml
lookback_days: 30
top_n_services: 10
```

### 2. Confirm AWS credentials work

```bash
aws sts get-caller-identity
```

Expected output (values will be your account):

```json
{
    "UserId": "AIDAXXXXXXXXXXXXXXXXX",
    "Account": "123456789012",
    "Arn": "arn:aws:iam::123456789012:assumed-role/YourRole/session"
}
```

### 3. Confirm the CLI installed correctly

```bash
aws-cost-optimizer --help
```

You should see the list of subcommands: `report`, `alerts`, `metrics`, `recommendations`,
`tags`, `correlate`, `analyze`.

---

## Step 1 — Spend overview (`report`)

This command queries AWS Cost Explorer for the last 30 days of spend. No resource creation
required — it works against historical billing data immediately.

```bash
aws-cost-optimizer report --days 30
```

**What you will see:**

- **Spend Overview panel** — period total, month-to-date (MTD) amount, and a forecast for
  month-end based on linear extrapolation of daily spend.
- **Top Services by Spend** — your top 10 services ranked by dollar amount.
- **Top Movers (WoW Growth)** — services whose spend increased most week-over-week.

**Things to verify:**

- The MTD figure should be close to what you see in the AWS Billing console under
  "Bills → Month-to-date charges".
- If EC2, EKS, S3, or NAT Gateway are significant spenders, they should appear in
  "Top Services".

**Try JSON output:**

```bash
aws-cost-optimizer report --days 30 --output json | \
  jq '{mtd, forecast, top_services: [.top_by_spend[].service]}'
```

---

## Step 2 — Anomaly detection (`alerts`)

Compares the last 7 days of spend to the prior 7 days and flags services with significant
cost increases. Works against historical billing data.

```bash
aws-cost-optimizer alerts --mode wow
```

**What you will see:**

- A table of services with cost anomalies (if any). Each row shows: service name, current
  spend, prior spend, % change, and severity (LOW / MEDIUM / HIGH).
- If no anomalies exist, you'll see a "No anomalies detected" message — that's a good result.

**Try other modes:**

```bash
# Month-over-month comparison (catches slower trends like S3 storage growth)
aws-cost-optimizer alerts --mode mom --min-severity LOW

# Rolling 4-week baseline
aws-cost-optimizer alerts --mode rolling
```

**Check the exit code (useful for CI pipelines):**

```bash
aws-cost-optimizer alerts --mode wow
echo "Exit code: $?"   # 0 = no MEDIUM/HIGH anomalies, 1 = at least one found
```

---

## Step 3 — Create a test EBS volume

This creates a single 10 GiB unattached EBS volume to demonstrate the `unattached_ebs`
recommendation. Cost: ~$0.08 (less than 1 cent/hour). You will delete it in Step 10.

```bash
# Get your default VPC's AZ — pick any AZ in your current region
aws ec2 describe-availability-zones --query 'AvailabilityZones[0].ZoneName' --output text
```

Note the AZ name (e.g. `us-east-1a`), then create the volume:

```bash
aws ec2 create-volume \
  --availability-zone us-east-1a \
  --size 10 \
  --volume-type gp3 \
  --tag-specifications 'ResourceType=volume,Tags=[{Key=Name,Value=cost-optimizer-demo}]'
```

Note the `VolumeId` from the output (e.g. `vol-0abc123def456789`). The volume will be in
`available` state immediately — no waiting required.

---

## Step 4 — Storage recommendations (`recommendations --service ebs`)

The `unattached_ebs` heuristic uses the EC2 `DescribeVolumes` API directly (not CloudWatch),
so the test volume you just created will appear immediately.

```bash
aws-cost-optimizer recommendations --service ebs
```

**What you will see:**

The recommendation panel will include an entry like:

```
Unattached EBS Volume — vol-0abc123def456789
  Type: gp3 | Size: 10 GiB
  Estimated savings: $0.80/month
  Suggestion: Delete or snapshot if no longer needed.
```

Any other unattached volumes in your account will also appear here.

**Try JSON output to inspect the savings estimate:**

```bash
aws-cost-optimizer recommendations --service ebs --output json | \
  jq '.recommendations[] | select(.heuristic == "unattached_ebs") | {resource_id, detail, estimated_savings}'
```

---

## Step 5 — Full recommendations scan

Run all 16 heuristic checks across every service. This may take 30–60 seconds because it
calls several AWS APIs (EC2, RDS, Lambda, EKS, CloudWatch, Cost Explorer).

```bash
aws-cost-optimizer recommendations
```

**What you will see:**

Results sorted by estimated monthly savings (highest first). Typical findings on a real
account include:

- Idle or oversized EC2 instances (if any)
- Underutilized RDS instances
- Stale Lambda functions (zero invocations for the metric window)
- The unattached EBS volume you just created
- RI/SP utilization if you have Reserved Instances or Savings Plans

**Show only MEDIUM and HIGH severity:**

```bash
aws-cost-optimizer recommendations --min-severity MEDIUM
```

**Show top 5 by savings in JSON:**

```bash
aws-cost-optimizer recommendations --output json | \
  jq '[.recommendations | sort_by(-.estimated_savings)[:5][] | {heuristic, title, estimated_savings}]'
```

---

## Step 6 — CloudWatch metrics (`metrics`)

Queries CloudWatch for utilization over the last 7 days for your running resources. You need
at least one running EC2 instance, RDS instance, or Lambda function for data to appear.

```bash
# Check what services you're running — see which have resources
aws-cost-optimizer metrics --service ec2 --window 7d
aws-cost-optimizer metrics --service rds --window 7d
aws-cost-optimizer metrics --service lambda --window 7d
```

**What you will see:**

A table per service showing each resource with: avg utilization, max utilization, and a
health status (HEALTHY / WARNING / CRITICAL).

- CRITICAL fires when avg CPU > 80% (configurable via `metric_thresholds.critical_pct`)
- WARNING fires when avg CPU > 60%

**If you have ALBs or NAT Gateways:**

```bash
aws-cost-optimizer metrics --service alb --window 7d
aws-cost-optimizer metrics --service natgateway --window 7d
```

**If you have EKS clusters with Container Insights enabled:**

```bash
aws-cost-optimizer metrics --service eks --window 7d
```

> If Container Insights is not enabled, the EKS command will return no metric rows
> (clusters are listed but metrics are empty). Enable it via the EKS console → Observability
> → Container Insights → Enable.

**Run all services at once:**

```bash
aws-cost-optimizer metrics --service all --window 7d
```

---

## Step 7 — Cost allocation tag audit (`tags`)

Reports what percentage of spend per service is missing each required tag. Requires two
setup steps first.

### 7a. Activate cost allocation tags in AWS Billing

1. Go to [AWS Billing → Cost allocation tags](https://console.aws.amazon.com/billing/home#/tags)
2. Find the tags you want to audit (e.g. `Environment`, `Team`)
3. Click **Activate** — Cost Explorer will start tracking them (takes up to 24 hours)

### 7b. Add required tags to config.yaml

```yaml
required_tags:
  - Environment
  - Team
```

### 7c. Run the tags command

```bash
aws-cost-optimizer tags --days 30
```

**What you will see:**

One panel per tag key showing a table of services with their tagged vs. untagged spend:

```
Cost Tag Coverage — Environment
┌───────────────────────────────────┬──────────┬──────────┬─────────────┐
│ Service                           │ Total    │ Untagged │ Untagged %  │
├───────────────────────────────────┼──────────┼──────────┼─────────────┤
│ Amazon EC2                        │ $1,234   │ $856     │ 69%         │
│ Amazon Virtual Private Cloud      │ $312     │ $312     │ 100%        │
│ Amazon RDS                        │ $210     │ $42      │ 20%         │
└───────────────────────────────────┴──────────┴──────────┴─────────────┘
```

High untagged % on VPC / NAT Gateway is common — these resources are often created without
tags.

---

## Step 8 — CloudTrail correlation (`correlate`)

Detects cost anomalies (same as `alerts`) then searches CloudTrail for infrastructure
changes that could explain them. Works best when your account had a real cost spike in the
last 7–30 days.

```bash
aws-cost-optimizer correlate --mode wow
```

**What you will see:**

- If there are cost anomalies AND matching CloudTrail events, you'll see panels like:
  ```
  Amazon EC2 — HIGH (+78%)
  ┌──────────────────────┬──────────────────┬──────────────┬──────────────────────┐
  │ Time                 │ Event            │ User         │ Resources            │
  ├──────────────────────┼──────────────────┼──────────────┼──────────────────────┤
  │ 2026-02-14 09:12 UTC │ RunInstances     │ terraform    │ i-0abc123, i-0def456 │
  │ 2026-02-14 09:10 UTC │ UpdateAutoScalingGroup │ ci-runner │ my-asg          │
  └──────────────────────┴──────────────────┴──────────────┴──────────────────────┘
  ```
- If there are anomalies but no matching events → the event may be older than the CT window
  or may not be in the tracked set.
- If there are no anomalies → "No anomalies to correlate."

> **Note:** CloudTrail events appear 5–15 minutes after the action. If you created the EBS
> volume in Step 3 and run correlate immediately, `CreateVolume` won't appear because EBS
> is not in the CE anomaly tracking (it costs too little individually). To see CT events,
> you need a service that generated an actual cost spike this week.

**Limit to high-confidence findings:**

```bash
aws-cost-optimizer correlate --mode wow --min-severity HIGH --max-events 5
```

---

## Step 9 — AI analysis (`analyze`)

Passes all cost data, CloudWatch metrics, and recommendations to Claude for a natural-
language summary with prioritized actions.

### Setup: get an Anthropic API key

Visit [console.anthropic.com](https://console.anthropic.com) → API Keys → Create key.

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

### Run the analysis

```bash
aws-cost-optimizer analyze --model claude-haiku-4-5-20251001
```

`haiku` is faster and cheaper for routine checks. Use `claude-sonnet-4-6` for more detailed
analysis.

**What you will see:**

Streaming markdown output with sections:
1. **Executive Summary** — current spend, top cost drivers, trend
2. **Anomalies** — services with unusual cost increases
3. **Optimization Opportunities** — top recommendations by savings, ordered by priority
4. **Next Steps** — 3–5 concrete actions with estimated monthly impact

**Machine-readable output:**

```bash
aws-cost-optimizer analyze --model claude-haiku-4-5-20251001 --output json | jq '.analysis' -r
```

---

## Step 10 — Teardown

Delete the test EBS volume created in Step 3.

```bash
# Replace with your actual volume ID from Step 3
aws ec2 delete-volume --volume-id vol-0abc123def456789
```

Verify it's gone:

```bash
aws ec2 describe-volumes \
  --filters Name=tag:Name,Values=cost-optimizer-demo \
  --query 'Volumes[*].{Id:VolumeId,State:State}'
# Expected: empty list []
```

---

## Quick reference — what each step tests

| Step | Command | Data source | Resource creation? |
|------|---------|-------------|-------------------|
| 1 | `report` | Cost Explorer (historical) | No |
| 2 | `alerts` | Cost Explorer (historical) | No |
| 3 | _(setup)_ | — | Yes — 10 GiB EBS volume |
| 4 | `recommendations --service ebs` | EC2 DescribeVolumes | No |
| 5 | `recommendations` | EC2, RDS, Lambda, CE, CW | No |
| 6 | `metrics` | CloudWatch (live resources) | No |
| 7 | `tags` | Cost Explorer tag groups | No |
| 8 | `correlate` | CE anomalies + CloudTrail | No |
| 9 | `analyze` | All of the above + Claude API | No |
| 10 | _(teardown)_ | — | Deletes EBS volume |

---

## Troubleshooting

**`AccessDeniedException` on Cost Explorer**

Your IAM role needs `ce:GetCostAndUsage` and related CE permissions. See the
[IAM permissions section in README.md](../README.md#iam-permissions) for the minimum policy.

**`report` shows $0 or missing services**

Cost Explorer can take 24–48 hours to reflect new charges. Also check `excluded_services`
in `config.yaml` — `Tax` and `Support` are excluded by default.

**`metrics` shows no data for a service**

- EC2/RDS/Lambda: the resource must be running during the metric window.
- EKS: requires Container Insights enabled on the cluster.
- S3: metrics are daily-only with a 2-day delay; use `--window 1m` not `--window 1d`.
- CloudFront: metrics are only published in `us-east-1`; make sure your AWS region is
  set to `us-east-1` or the CLI will find distributions but get no data.

**`correlate` shows no events**

- CloudTrail must be enabled: `aws cloudtrail describe-trails`
- Events take 5–15 minutes to appear
- Only cost-affecting write events are tracked (not all CloudTrail events)
- LookupEvents only covers the last 90 days

**`tags` returns a `UsageError`**

Set `required_tags` in `config.yaml` and activate those tags as cost allocation tags
in the [AWS Billing console](https://console.aws.amazon.com/billing/home#/tags).

**`analyze` fails with missing API key**

```bash
export ANTHROPIC_API_KEY=sk-ant-...
# Or add it to your shell profile (~/.zshrc, ~/.bashrc)
```
