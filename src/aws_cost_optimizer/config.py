from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

from aws_cost_optimizer.models import (
    DEFAULT_VOLUME_PRICES,
    MetricThresholds,
    RecommendationThresholds,
    SeverityThresholds,
)

# Top-level YAML keys copied as they are to the Config field of the same name.
_PLAIN_KEYS = (
    "lookback_days",
    "top_n_services",
    "excluded_services",
    "baseline_window_weeks",
    "metric_window",
    "metrics_services",
    "required_tags",
    "regions",
)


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


def _known_fields(thresholds_class, data: dict, section: str):
    """Build a thresholds dataclass from one YAML section, ignoring unknown keys."""
    names = {f.name for f in fields(thresholds_class)}
    chosen = data.get(section, {})
    return thresholds_class(**{k: v for k, v in chosen.items() if k in names})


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

            # Only keys present in the file are passed on: every default lives
            # in the Config dataclass and nowhere else.
            values = {key: data[key] for key in _PLAIN_KEYS if key in data}
            model_settings = data.get("llm", {})
            if "model" in model_settings:
                values["llm_model"] = model_settings["model"]
            if "max_tokens" in model_settings:
                values["llm_max_tokens"] = model_settings["max_tokens"]

            return Config(
                **values,
                severity_thresholds=_known_fields(SeverityThresholds, data, "severity_thresholds"),
                metric_thresholds=_known_fields(MetricThresholds, data, "metric_thresholds"),
                recommendation_thresholds=_known_fields(
                    RecommendationThresholds, data, "recommendation_thresholds"
                ),
                volume_prices={**DEFAULT_VOLUME_PRICES, **data.get("volume_prices", {})},
            )

    return Config()
