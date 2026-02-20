"""Unit tests for config loader."""
import pytest

from aws_cost_optimizer.config import Config, load_config


class TestLoadConfig:
    def test_returns_defaults_when_no_file_found(self, tmp_path):
        cfg = load_config(tmp_path / "nonexistent.yaml")
        assert cfg == Config()

    def test_reads_all_fields_from_yaml(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            "lookback_days: 14\n"
            "anomaly_threshold_pct: 30.0\n"
            "top_n_services: 5\n"
            "excluded_services:\n"
            "  - Tax\n"
            "  - Support\n"
        )
        cfg = load_config(config_file)
        assert cfg.lookback_days == 14
        assert cfg.anomaly_threshold_pct == 30.0
        assert cfg.top_n_services == 5
        assert cfg.excluded_services == ["Tax", "Support"]

    def test_partial_yaml_preserves_defaults(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("top_n_services: 3\n")
        cfg = load_config(config_file)
        assert cfg.top_n_services == 3
        assert cfg.lookback_days == Config.lookback_days
        assert cfg.anomaly_threshold_pct == Config.anomaly_threshold_pct
        assert cfg.excluded_services == []

    def test_empty_yaml_returns_defaults(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("")
        cfg = load_config(config_file)
        assert cfg == Config()

    def test_explicit_path_takes_priority(self, tmp_path):
        explicit = tmp_path / "explicit.yaml"
        explicit.write_text("lookback_days: 7\n")
        # Even if a config.yaml exists in cwd, explicit path wins
        cfg = load_config(explicit)
        assert cfg.lookback_days == 7

    def test_excluded_services_defaults_to_empty_list(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("lookback_days: 30\n")
        cfg = load_config(config_file)
        assert cfg.excluded_services == []
