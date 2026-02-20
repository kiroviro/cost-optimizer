from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

from aws_cost_optimizer.models import SeverityThresholds


@dataclass
class Config:
    lookback_days: int = 30
    top_n_services: int = 10
    excluded_services: list[str] = field(default_factory=list)
    baseline_window_weeks: int = 4
    severity_thresholds: SeverityThresholds = field(default_factory=SeverityThresholds)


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

            return Config(
                lookback_days=data.get("lookback_days", 30),
                top_n_services=data.get("top_n_services", 10),
                excluded_services=data.get("excluded_services", []),
                baseline_window_weeks=data.get("baseline_window_weeks", 4),
                severity_thresholds=thresholds,
            )

    return Config()
