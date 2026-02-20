# Manual Testing Guide

This document covers how to test each command against a real AWS account.
All unit tests (`pytest tests/`) run without AWS credentials. These scenarios
require credentials and a live account.

## Prerequisites

```bash
pip install -e ".[dev]"
cp config.example.yaml config.yaml   # then edit config.yaml for your account
export AWS_PROFILE=your-profile      # or configure via AWS_ACCESS_KEY_ID etc.
aws sts get-caller-identity           # confirm credentials work
```

---

## Scenario 1 — `report`: Spend overview

**What to verify:**
- MTD figure matches what you see in the AWS Billing console
- Forecast is reasonable (linear extrapolation of daily average)
- Top services table matches Billing console top services

```bash
aws-cost-optimizer report --days 30
aws-cost-optimizer report --days 7
aws-cost-optimizer report --output json | jq '.mtd'
```

**Edge cases:**
- Account with zero spend → should show $0.00 gracefully
- First day of month → forecast may be absent (< 2 data points)

---

## Scenario 2 — `alerts`: Anomaly detection

**What to verify:**
- WoW mode detects a service that spiked this week
- Rolling mode baseline smooths out week-to-week variation
- Exit code is 1 when MEDIUM+ anomalies exist, 0 when clean

```bash
aws-cost-optimizer alerts --mode wow
aws-cost-optimizer alerts --mode mom --min-severity HIGH
aws-cost-optimizer alerts --mode rolling
aws-cost-optimizer alerts --output json | jq '.anomalies | length'

# CI exit code check
aws-cost-optimizer alerts --mode wow; echo "Exit: $?"
```

**To trigger a visible anomaly:**
- Start an EC2 instance you don't normally run for a few days, then check WoW
- Or inspect a service that had a known deployment this week

---

## Scenario 3 — `metrics`: CloudWatch utilization

**What to verify:**
- EC2 instances appear with CPU utilization values matching CloudWatch console
- RDS instances show DatabaseConnections matching RDS Performance Insights
- CRITICAL/WARNING/HEALTHY classification aligns with thresholds in config.yaml

```bash
aws-cost-optimizer metrics --service ec2
aws-cost-optimizer metrics --service rds --window 7d
aws-cost-optimizer metrics --service lambda --service ec2 --breakdown
aws-cost-optimizer metrics --service all --window 1d
```

**If no resources appear:**
- Confirm the service has resources running in the region
- CloudWatchCollector uses `us-east-1` by default; check `region` parameter if your resources are elsewhere

---

## Scenario 4 — `recommendations`: Heuristic checks

**What to verify:**
- Idle EC2 instances (avg CPU < 5% over window) are flagged
- Unattached EBS volumes appear (check EC2 console → Volumes → Status=Available)
- EC2 rightsizing recommendations match what CE shows in the console
- Results sorted by estimated_savings descending

```bash
aws-cost-optimizer recommendations
aws-cost-optimizer recommendations --min-severity HIGH
aws-cost-optimizer recommendations --service ec2 --service rds
aws-cost-optimizer recommendations --output json | jq '.recommendations[:5]'
```

**RI/SP checks (new in Feature 6):**
```bash
# These require RIs or SPs to be purchased; they degrade gracefully if not
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic | startswith("ri_") or startswith("sp_"))'
```

---

## Scenario 5 — `tags`: Cost allocation tag audit

**Setup required (one-time):**
1. In [AWS Billing console → Cost allocation tags](https://console.aws.amazon.com/billing/home#/tags), activate at least one tag key (e.g., `Environment`)
2. Wait up to 24 hours for CE to start tracking it
3. Add `required_tags` to `config.yaml`:
   ```yaml
   required_tags:
     - Environment
     - Team
   ```

**What to verify:**
- Untagged % matches what you see in Cost Explorer grouped by tag
- Services with no tagging show 100% untagged
- Services that are fully tagged show 0%

```bash
aws-cost-optimizer tags
aws-cost-optimizer tags --days 7
aws-cost-optimizer tags --output json | jq '.tag_coverage[] | {tag: .tag_key, pct: .untagged_pct}'
```

**If all services show 100% untagged:**
- The tag key is not activated as a cost allocation tag — activate it in Billing console and wait 24h
- Or the tag exists on resources but was activated after the lookback window

---

## Scenario 6 — `correlate`: Cost + CloudTrail correlation

**Prerequisites:**
- CloudTrail must be enabled with management events (on by default for most accounts)
- At least one MEDIUM+ cost anomaly must exist for the selected mode

**What to verify:**
- Each anomaly shows the CloudTrail events that occurred in the same window
- RunInstances, CreateDBInstance, etc. appear for services with cost spikes
- `--max-events` controls how many events show per anomaly
- If no anomalies → "No cost-affecting changes found" message

```bash
aws-cost-optimizer correlate --mode wow
aws-cost-optimizer correlate --mode rolling --min-severity HIGH
aws-cost-optimizer correlate --max-events 5 --output json
```

**To test correlation manually:**
1. Run an EC2 instance (`aws ec2 run-instances ...`)
2. Wait ~15 minutes for CloudTrail to ingest the event
3. Run `aws-cost-optimizer correlate --mode wow`
4. The RunInstances event should appear under the EC2 anomaly

**If no events appear:**
- CloudTrail events can take 5–15 minutes to be available via LookupEvents
- LookupEvents only covers the last 90 days
- Verify CloudTrail is active: `aws cloudtrail describe-trails`

---

## Scenario 7 — `analyze`: AI-powered analysis

**Prerequisites:**
```bash
export ANTHROPIC_API_KEY=sk-ant-...
# Ensure llm.model is set in config.yaml
```

**What to verify:**
- Streaming output renders as formatted Markdown in the terminal
- Executive Summary calls out the highest-cost service correctly
- Priority Actions match the top recommendations
- JSON output contains the full analysis text

```bash
aws-cost-optimizer analyze --model claude-sonnet-4-6
aws-cost-optimizer analyze --model claude-haiku-4-5-20251001   # faster/cheaper
aws-cost-optimizer analyze --output json | jq '.analysis' -r
```

---

## Scenario 8 — JSON output pipeline

Verify that all commands produce valid JSON and can be piped:

```bash
# Find all HIGH severity anomalies
aws-cost-optimizer alerts --output json | jq '.anomalies[] | select(.severity=="HIGH")'

# Top 3 recommendations by savings
aws-cost-optimizer recommendations --output json | jq '[.recommendations[:3][].title]'

# Services with > 50% untagged spend
aws-cost-optimizer tags --output json | \
  jq '.tag_coverage[].by_service[] | select(.untagged_pct > 50) | {service, untagged_pct}'

# All changes found this week for HIGH anomalies
aws-cost-optimizer correlate --mode wow --min-severity HIGH --output json | \
  jq '.correlations[] | {service, events: [.events[].event_name]}'
```

---

## Scenario 9 — Edge cases and error handling

```bash
# Missing API key for analyze
unset ANTHROPIC_API_KEY
aws-cost-optimizer analyze --model claude-sonnet-4-6
# Expected: UsageError about missing ANTHROPIC_API_KEY

# Missing required_tags for tags command
# (remove required_tags from config.yaml first)
aws-cost-optimizer tags
# Expected: UsageError prompting to set required_tags

# Missing model for analyze
# (remove llm.model from config.yaml and don't pass --model)
aws-cost-optimizer analyze
# Expected: UsageError listing available models

# CloudWatch degradation (invalid service list — won't crash)
aws-cost-optimizer metrics --service ec2 --window 1q
# Expected: metrics with a longer window, no crash
```

---

## Checklist

| Command | Basic run | JSON output | Edge case |
|---------|-----------|-------------|-----------|
| `report` | [ ] | [ ] | [ ] Zero spend |
| `alerts` | [ ] | [ ] | [ ] Exit code |
| `metrics` | [ ] | [ ] | [ ] No resources |
| `recommendations` | [ ] | [ ] | [ ] RI/SP checks |
| `tags` | [ ] | [ ] | [ ] Unactivated tag |
| `correlate` | [ ] | [ ] | [ ] No anomalies |
| `analyze` | [ ] | [ ] | [ ] Missing API key |
