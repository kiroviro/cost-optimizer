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

## Service coverage at a glance

| Category | Services | Metrics | Heuristics |
|----------|----------|---------|------------|
| **Containers** | EKS | node_cpu_utilization, node_memory_utilization, pod_cpu_utilization | Underutilized cluster |
| **Storage** | EBS | VolumeThroughputPercentage, VolumeReadOps, VolumeWriteOps | Unattached volumes, low-throughput volumes |
| **Storage** | S3 | BucketSizeBytes, NumberOfObjects | Large bucket without lifecycle policy |
| **Networking** | ALB | RequestCount, TargetResponseTime, HTTPCode_Target_5XX_Count | Idle load balancer |
| **Networking** | NAT Gateway | BytesInFromSource, BytesOutToDestination, ActiveConnectionCount | High data transfer (VPC endpoint opportunity) |
| **Networking** | CloudFront | Requests, BytesDownloaded, TotalErrorRate | High error rate |
| **Compute** | EC2 | CPUUtilization, NetworkIn/Out | Idle instance, oversized instance |
| **Compute** | Lambda | Invocations, Duration, Errors | Stale function, high error rate |
| **Database** | RDS | CPUUtilization, DatabaseConnections, ReadIOPS, WriteIOPS | Idle instance |

> **EKS note:** Metrics require [Container Insights](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Container-Insights-setup-EKS-quickstart.html)
> to be enabled on the cluster. Without it the collector finds clusters but
> gets no metric data. Enable with:
> ```bash
> aws eks update-cluster-config --name <cluster> --logging '{"clusterLogging":[{"types":["api","audit","authenticator"],"enabled":true}]}'
> # Then enable Container Insights via the EKS console or eksctl
> ```

---

## Scenario 1 — `report`: Spend overview

**What to verify:**
- MTD figure matches the AWS Billing console
- Forecast is a reasonable linear extrapolation
- EKS, S3, NAT Gateway appear in top services if they are significant spenders

```bash
aws-cost-optimizer report --days 30
aws-cost-optimizer report --days 7
aws-cost-optimizer report --output json | jq '{mtd, forecast, top_by_spend: [.top_by_spend[].service]}'
```

**Edge cases:**
- Account with zero spend → should show $0.00 gracefully
- First day of month → forecast may be absent (< 2 data points)

---

## Scenario 2 — `alerts`: Anomaly detection

**What to verify:**
- A NAT Gateway data-transfer spike appears if cross-AZ traffic increased
- A new EKS node group deployment shows as an EC2/EKS cost increase
- S3 storage growth shows as a MEDIUM or LOW anomaly over monthly comparison

```bash
aws-cost-optimizer alerts --mode wow
aws-cost-optimizer alerts --mode mom --min-severity LOW   # catches gradual S3/EBS growth
aws-cost-optimizer alerts --mode rolling
aws-cost-optimizer alerts --output json | jq '.anomalies[] | {service, delta_pct, severity}'

# CI exit code: 1 if MEDIUM+ anomalies found, 0 if clean
aws-cost-optimizer alerts --mode wow; echo "Exit: $?"
```

**Triggering test anomalies:**
- **Storage**: Upload a large dataset to S3 (`aws s3 cp`) or create several unattached EBS volumes and wait a week
- **Networking**: Create a NAT Gateway and route traffic through it for a day
- **Containers**: Scale up an EKS node group beyond its normal size for a few days

---

## Scenario 3 — `metrics`: EKS, Storage, and Networking utilization

### EKS (requires Container Insights)

```bash
aws-cost-optimizer metrics --service eks --window 7d
aws-cost-optimizer metrics --service eks --window 2w --breakdown

# Verify values match CloudWatch Container Insights console:
# CloudWatch → Container Insights → EKS Clusters → node_cpu_utilization
aws-cost-optimizer metrics --service eks --output json | \
  jq '.fleet[] | select(.metric_name == "node_cpu_utilization") | {avg, max}'
```

**What to verify:**
- `node_cpu_utilization` and `node_memory_utilization` appear per cluster
- CRITICAL fires when avg CPU > 80% (configurable via `metric_thresholds.critical_pct`)
- If no data appears, Container Insights is not enabled (see note above)

### EBS (Storage)

```bash
aws-cost-optimizer metrics --service ebs --window 7d
aws-cost-optimizer metrics --service ebs --breakdown

# Check which volumes have low throughput utilization
aws-cost-optimizer metrics --service ebs --output json | \
  jq '.resources[] | select(.metric_name == "VolumeThroughputPercentage" and .avg < 10)'
```

**What to verify:**
- In-use volumes (`status=in-use`) appear; unattached ones are not listed here (they appear in `recommendations`)
- Low-throughput volumes (< 10% by default) are candidates for downsizing to `gp3`

### S3 (Storage)

```bash
aws-cost-optimizer metrics --service s3 --window 1m
# S3 metrics are daily-only with a ~2-day delay; use 1m or longer window
aws-cost-optimizer metrics --service s3 --output json | \
  jq '.resources[] | select(.metric_name == "BucketSizeBytes") | {resource_name, avg}'
```

**What to verify:**
- BucketSizeBytes matches what S3 Storage Lens shows
- S3 metrics only update once per day; the `1d` or `3d` window may return no data

### ALB (Networking)

```bash
aws-cost-optimizer metrics --service alb --window 7d
aws-cost-optimizer metrics --service alb --breakdown

# Identify load balancers with near-zero traffic
aws-cost-optimizer metrics --service alb --output json | \
  jq '.resources[] | select(.metric_name == "RequestCount" and .avg < 1)'
```

**What to verify:**
- RequestCount matches the CloudWatch ALB console metric
- High 5XX counts flag as WARNING/CRITICAL and indicate origin problems

### NAT Gateway (Networking)

```bash
aws-cost-optimizer metrics --service natgateway --window 7d
aws-cost-optimizer metrics --service natgateway --breakdown

# Check average bytes flowing through each gateway
aws-cost-optimizer metrics --service natgateway --output json | \
  jq '.resources[] | select(.metric_name == "BytesInFromSource") | {resource_name, avg}'
```

**What to verify:**
- High `BytesInFromSource` (> 100 GiB/period) triggers a VPC endpoint recommendation
- Values match the NAT Gateway CloudWatch dashboard

### CloudFront (Networking)

```bash
aws-cost-optimizer metrics --service cloudfront --window 7d
# Note: CloudFront metrics are always collected from us-east-1 regardless of region setting

aws-cost-optimizer metrics --service cloudfront --output json | \
  jq '.resources[] | select(.metric_name == "TotalErrorRate") | {resource_name, avg}'
```

**What to verify:**
- TotalErrorRate matches CloudFront distribution metrics in the console
- Values are 0 for distributions that don't exist in the account → no rows returned

### Combined storage + networking run

```bash
aws-cost-optimizer metrics --service ebs --service s3 --service alb \
                           --service natgateway --service cloudfront --window 7d

# Full account sweep
aws-cost-optimizer metrics --service all --window 7d --no-breakdown
```

---

## Scenario 4 — `recommendations`: EKS, Storage, and Networking heuristics

### EKS — Underutilized cluster

**Heuristic:** `underutilized_eks` — fires when avg node CPU < 5% AND avg node memory < 20%.

```bash
aws-cost-optimizer recommendations --service eks
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic == "underutilized_eks")'
```

**To trigger:** Deploy an EKS cluster with oversized node groups and leave it idle for the metric window.

**Recommendation detail includes:** node CPU %, memory %, suggestion to scale down node groups or enable Karpenter.

---

### EBS — Unattached volumes and low throughput

**Heuristics:** `unattached_ebs` (state=available), `low_throughput_ebs` (throughput % < 10%).

```bash
# List unattached volumes in the account
aws ec2 describe-volumes --filters Name=status,Values=available \
  --query 'Volumes[*].{Id:VolumeId,Size:Size,Type:VolumeType}' --output table

aws-cost-optimizer recommendations --service ebs
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic | startswith("unattached") or startswith("low_throughput"))'
```

**Savings estimate:** Unattached EBS uses published on-demand rates (gp3: $0.08/GiB/month, gp2: $0.10, io1: $0.125).

**To trigger:** Detach an EBS volume (`aws ec2 detach-volume --volume-id vol-xxx`) and run recommendations.

---

### S3 — Large buckets without lifecycle policies

**Heuristic:** `large_s3` — fires when avg bucket size > 1,000 GiB (configurable via `large_bucket_gb`).

```bash
aws-cost-optimizer recommendations --service s3
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic == "large_s3") | {resource_name, detail, estimated_savings}'
```

**What the recommendation suggests:** Review lifecycle policies; consider S3 Intelligent-Tiering or Glacier for infrequently accessed data.

**To test with a lower threshold** (useful if your buckets are < 1 TiB):
```yaml
# config.yaml
recommendation_thresholds:
  large_bucket_gb: 10.0   # flag buckets over 10 GiB for testing
```

---

### ALB — Idle load balancer

**Heuristic:** `idle_alb` — fires when avg RequestCount < 1 per CloudWatch period.

```bash
aws-cost-optimizer recommendations --service alb
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic == "idle_alb")'
```

**To trigger:** Create an ALB and don't send traffic to it. After the metric window has elapsed with near-zero requests, it will be flagged.

---

### NAT Gateway — High data transfer

**Heuristic:** `high_nat_transfer` — fires when avg BytesInFromSource > 100 GiB/period.

```bash
aws-cost-optimizer recommendations --service natgateway
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic == "high_nat_transfer") | {resource_name, detail}'
```

**What the recommendation suggests:** Add VPC Gateway Endpoints for S3 and DynamoDB (free) and Interface Endpoints for other services to eliminate NAT Gateway charges.

**To test with a lower threshold:**
```yaml
recommendation_thresholds:
  high_nat_bytes_gb: 1.0   # flag any gateway passing > 1 GiB
```

---

### CloudFront — High error rate

**Heuristic:** `high_cloudfront_errors` — fires when avg TotalErrorRate > 5%.

```bash
aws-cost-optimizer recommendations --service cloudfront
aws-cost-optimizer recommendations --output json | \
  jq '.recommendations[] | select(.heuristic == "high_cloudfront_errors")'
```

**What the recommendation suggests:** Investigate origin errors to reduce failed requests and unnecessary data transfer costs.

---

### Full recommendations run

```bash
# All services, all severities
aws-cost-optimizer recommendations --min-severity LOW

# Storage + networking only
aws-cost-optimizer recommendations --service ebs --service s3 \
                                   --service alb --service natgateway --service cloudfront

# Sort output by savings, show top 10
aws-cost-optimizer recommendations --output json | \
  jq '[.recommendations | sort_by(-.estimated_savings)[:10][] | {heuristic, title, estimated_savings}]'
```

---

## Scenario 5 — `tags`: Cost allocation tag audit

**Setup required (one-time):**
1. In [AWS Billing console → Cost allocation tags](https://console.aws.amazon.com/billing/home#/tags), activate the tags you want to audit
2. Wait up to 24 hours for CE to start tracking them
3. Add to `config.yaml`:
   ```yaml
   required_tags:
     - Environment
     - Team
     - CostCenter
   ```

**Useful tags to check for EKS/Networking:**
- EKS clusters and node groups should have `Environment` and `Team`
- NAT Gateways and VPCs often lack tags despite significant spend

```bash
aws-cost-optimizer tags
aws-cost-optimizer tags --days 7
aws-cost-optimizer tags --output json | \
  jq '.tag_coverage[] | {tag: .tag_key, untagged_pct, worst_service: .by_service[0].service}'
```

---

## Scenario 6 — `correlate`: Cost + CloudTrail correlation

**Services with CloudTrail correlation support:**

| Service | Tracked events |
|---------|----------------|
| EC2 | RunInstances, StartInstances, ModifyInstanceType, CreateAutoScalingGroup, UpdateAutoScalingGroup |
| EKS | CreateCluster, CreateNodegroup, UpdateNodegroupConfig, UpdateClusterConfig |
| EBS/NAT/VPC | CreateNatGateway, CreateVpcEndpoint, CreateTransitGateway |
| ALB | CreateLoadBalancer, CreateTargetGroup |
| S3 | CreateBucket, PutBucketReplication |
| CloudFront | CreateDistribution, UpdateDistribution |
| RDS | CreateDBInstance, ModifyDBInstance, RestoreDBInstanceFromDBSnapshot |

```bash
aws-cost-optimizer correlate --mode wow
aws-cost-optimizer correlate --mode rolling --min-severity HIGH
aws-cost-optimizer correlate --max-events 5 --output json
```

**To test EKS correlation manually:**
1. Scale a node group: `aws eks update-nodegroup-config --cluster-name <c> --nodegroup-name <ng> --scaling-config desiredSize=5,...`
2. Wait ~15 minutes for CloudTrail to ingest
3. Run `aws-cost-optimizer correlate --mode wow` → `UpdateNodegroupConfig` should appear under EKS

**To test Networking correlation:**
1. Create a NAT Gateway: `aws ec2 create-nat-gateway --subnet-id subnet-xxx --allocation-id eipalloc-xxx`
2. Run `aws-cost-optimizer correlate --mode wow` → `CreateNatGateway` should appear under VPC

**If no events appear:**
- CloudTrail events take 5–15 minutes to appear via LookupEvents
- Verify CloudTrail is active: `aws cloudtrail describe-trails`

---

## Scenario 7 — `analyze`: AI-powered analysis

```bash
export ANTHROPIC_API_KEY=sk-ant-...

# Full analysis including EKS, storage, networking
aws-cost-optimizer analyze --model claude-sonnet-4-6

# Faster and cheaper for routine checks
aws-cost-optimizer analyze --model claude-haiku-4-5-20251001

# Machine-readable output for logging
aws-cost-optimizer analyze --output json | jq '.analysis' -r
```

**What to verify:**
- Streaming output renders as formatted Markdown in the terminal
- Executive Summary references the highest-cost services (EKS, NAT Gateway, S3 if they're significant)
- Priority Actions include storage/networking recommendations from the heuristics

---

## Scenario 8 — JSON output pipeline

```bash
# EKS and networking anomalies only
aws-cost-optimizer alerts --output json | \
  jq '.anomalies[] | select(.service | test("EKS|CloudFront|NAT|VPC|Elastic Load"))'

# Storage and networking recommendations, sorted by savings
aws-cost-optimizer recommendations --output json | \
  jq '[.recommendations[] | select(.service | test("EBS|S3|ALB|NAT|CloudFront")) | {service, title, estimated_savings}] | sort_by(-.estimated_savings)'

# Tag coverage for networking services
aws-cost-optimizer tags --output json | \
  jq '.tag_coverage[].by_service[] | select(.service | test("NAT|VPC|CloudFront|Elastic Load")) | {service, untagged_pct}'

# CloudTrail events for EKS and networking spikes
aws-cost-optimizer correlate --mode wow --output json | \
  jq '.correlations[] | select(.service | test("EKS|VPC|Elastic Load")) | {service, events: [.events[].event_name]}'
```

---

## Scenario 9 — Edge cases

```bash
# EKS with Container Insights disabled — returns no metric data, no crash
aws-cost-optimizer metrics --service eks
# Expected: empty output or "no resources" if CI is not enabled

# S3 with short window — daily metrics only, 1d window returns nothing
aws-cost-optimizer metrics --service s3 --window 1d
# Expected: empty (S3 metrics have a 2-day delay; use --window 1m)

# NAT Gateway in a region with no gateways
aws-cost-optimizer metrics --service natgateway
# Expected: empty output, no crash

# Missing API key for analyze
unset ANTHROPIC_API_KEY
aws-cost-optimizer analyze --model claude-sonnet-4-6
# Expected: UsageError about missing ANTHROPIC_API_KEY

# Missing required_tags for tags command
aws-cost-optimizer tags
# Expected: UsageError prompting to set required_tags in config.yaml
```

---

## Checklist

| Scenario | Command | EKS | Storage (EBS/S3) | Networking (ALB/NAT/CF) | JSON |
|----------|---------|-----|------------------|------------------------|------|
| 1 — Spend overview | `report` | [ ] | [ ] | [ ] | [ ] |
| 2 — Anomalies | `alerts` | [ ] | [ ] | [ ] | [ ] |
| 3 — Metrics | `metrics` | [ ] | [ ] | [ ] | [ ] |
| 4 — Recommendations | `recommendations` | [ ] | [ ] | [ ] | [ ] |
| 5 — Tag audit | `tags` | [ ] | [ ] | [ ] | [ ] |
| 6 — Correlation | `correlate` | [ ] | [ ] | [ ] | [ ] |
| 7 — AI analysis | `analyze` | — | — | — | [ ] |
