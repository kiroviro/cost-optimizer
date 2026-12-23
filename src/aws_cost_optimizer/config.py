from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

from aws_cost_optimizer.models import (
    DEFAULT_VOLUME_PRICES,
    MetricThresholds,
    RecommendationThresholds,
    SeverityThresholds,
)

_ALL_METRIC_SERVICES = ["ec2", "rds", "lambda", "alb", "eks", "ebs", "s3", "natgateway", "cloudfront"]


@dataclass
class Config:
    lookback_days: int = 30
    top_n_services: int = 10
    excluded_services: list[str] = field(default_factory=list)
    baseline_window_weeks: int = 4
    severity_thresholds: SeverityThresholds = field(default_factory=SeverityThresholds)
    metric_window: str = "7d"
    metrics_services: list[str] = field(default_factory=lambda: ["ec2", "rds", "lambda", "alb"])
    metric_thresholds: MetricThresholds = field(default_factory=MetricThresholds)
    recommendation_thresholds: RecommendationThresholds = field(default_factory=RecommendationThresholds)
    required_tags: list[str] = field(default_factory=list)
    llm_model: str | None = None
    llm_max_tokens: int = 2048
    # Regions scanned by metrics, recommendations, correlate and analyze.
    # Empty → the region of the AWS session; ["all"] → every enabled region.
    regions: list[str] = field(default_factory=list)
    # EBS list prices in $ per GiB-month; entries override the us-east-1 defaults.
    volume_prices: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_VOLUME_PRICES))


def load_config(path: str | Path | None = None) -> Config:
    """Load config from YAML file, falling back to defaults if not found."""
    candidates = [path] if path else []
    candidates += [
        Path("config.yaml"),
        Path.home() / ".aws-cost-optimizer.yaml",
    ]

    for candidate in candidates:
        p = Path(candidate)
        if p.exists():
            with p.open() as f:
                data = yaml.safe_load(f) or {}

            valid_threshold_keys = {f.name for f in fields(SeverityThresholds)}
            thresholds_data = data.get("severity_thresholds", {})
            thresholds = SeverityThresholds(
                **{k: v for k, v in thresholds_data.items() if k in valid_threshold_keys}
            )

            valid_metric_keys = {f.name for f in fields(MetricThresholds)}
            metric_data = data.get("metric_thresholds", {})
            metric_thresholds = MetricThresholds(
                **{k: v for k, v in metric_data.items() if k in valid_metric_keys}
            )

            valid_rec_keys = {f.name for f in fields(RecommendationThresholds)}
            rec_data = data.get("recommendation_thresholds", {})
            recommendation_thresholds = RecommendationThresholds(
                **{k: v for k, v in rec_data.items() if k in valid_rec_keys}
            )

            return Config(
                lookback_days=data.get("lookback_days", 30),
                top_n_services=data.get("top_n_services", 10),
                excluded_services=data.get("excluded_services", []),
                baseline_window_weeks=data.get("baseline_window_weeks", 4),
                severity_thresholds=thresholds,
                metric_window=data.get("metric_window", "7d"),
                metrics_services=data.get("metrics_services", ["ec2", "rds", "lambda", "alb"]),
                metric_thresholds=metric_thresholds,
                recommendation_thresholds=recommendation_thresholds,
                required_tags=data.get("required_tags", []),
                llm_model=data.get("llm", {}).get("model"),
                llm_max_tokens=data.get("llm", {}).get("max_tokens", 2048),
                regions=data.get("regions", []),
                volume_prices={**DEFAULT_VOLUME_PRICES, **data.get("volume_prices", {})},
            )

    return Config()
