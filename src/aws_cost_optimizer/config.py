from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Config:
    lookback_days: int = 30
    anomaly_threshold_pct: float = 20.0
    top_n_services: int = 10
    excluded_services: list[str] = field(default_factory=list)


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
            return Config(
                lookback_days=data.get("lookback_days", Config.lookback_days),
                anomaly_threshold_pct=data.get(
                    "anomaly_threshold_pct", Config.anomaly_threshold_pct
                ),
                top_n_services=data.get("top_n_services", Config.top_n_services),
                excluded_services=data.get("excluded_services", []),
            )

    return Config()
