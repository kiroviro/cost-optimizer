"""Unit tests for config loader."""
from dataclasses import replace

from aws_cost_optimizer.config import Config, load_config
from aws_cost_optimizer.models import SeverityThresholds


class TestLoadConfig:
    def test_returns_defaults_when_no_file_found(self, tmp_path):
        cfg = load_config(tmp_path / "nonexistent.yaml")
        assert cfg == Config()

    def test_reads_all_fields_from_yaml(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            "lookback_days: 14\n"
            "top_n_services: 5\n"
            "baseline_window_weeks: 8\n"
            "excluded_services:\n"
            "  - Tax\n"
            "  - Support\n"
            "severity_thresholds:\n"
            "  medium_pct: 15.0\n"
            "  high_pct: 40.0\n"
            "  medium_dollars: 300.0\n"
            "  high_dollars: 1500.0\n"
        )
        cfg = load_config(config_file)
        assert cfg.lookback_days == 14
        assert cfg.top_n_services == 5
        assert cfg.baseline_window_weeks == 8
        assert cfg.excluded_services == ["Tax", "Support"]
        assert cfg.severity_thresholds.medium_pct == 15.0
        assert cfg.severity_thresholds.high_pct == 40.0
        assert cfg.severity_thresholds.medium_dollars == 300.0
        assert cfg.severity_thresholds.high_dollars == 1500.0

    def test_partial_yaml_preserves_defaults(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("top_n_services: 3\n")
        cfg = load_config(config_file)
        assert cfg.top_n_services == 3
        assert cfg.lookback_days == Config.lookback_days
        assert cfg.baseline_window_weeks == Config.baseline_window_weeks
        assert cfg.severity_thresholds == SeverityThresholds()

    def test_partial_severity_thresholds_preserves_defaults(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("severity_thresholds:\n  medium_pct: 10.0\n")
        cfg = load_config(config_file)
        assert cfg.severity_thresholds.medium_pct == 10.0
        assert cfg.severity_thresholds.high_pct == SeverityThresholds().high_pct
        assert cfg.severity_thresholds.medium_dollars == SeverityThresholds().medium_dollars

    def test_file_changes_only_the_keys_it_sets(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("top_n_services: 3\nllm:\n  model: test-model\n")
        expected = replace(Config(), top_n_services=3, llm_model="test-model")
        assert load_config(config_file) == expected

    def test_empty_yaml_returns_defaults(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("")
        assert load_config(config_file) == Config()

    def test_explicit_path_takes_priority(self, tmp_path):
        explicit = tmp_path / "explicit.yaml"
        explicit.write_text("lookback_days: 7\n")
        cfg = load_config(explicit)
        assert cfg.lookback_days == 7

    def test_excluded_services_defaults_to_empty_list(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("lookback_days: 30\n")
        assert load_config(config_file).excluded_services == []

    def test_unknown_severity_threshold_keys_are_ignored(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            "severity_thresholds:\n"
            "  medium_pct: 25.0\n"
            "  unknown_key: 999\n"
        )
        cfg = load_config(config_file)
        assert cfg.severity_thresholds.medium_pct == 25.0

    def test_reads_regions(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("regions:\n  - eu-central-1\n  - us-west-2\n")
        assert load_config(config_file).regions == ["eu-central-1", "us-west-2"]
        assert Config().regions == []

    def test_volume_prices_override_single_volume_types(self, tmp_path):
        config_file = tmp_path / "config.yaml"
        config_file.write_text("volume_prices:\n  gp3: 0.0952\n")
        prices = load_config(config_file).volume_prices
        assert prices["gp3"] == 0.0952
        assert prices["gp2"] == Config().volume_prices["gp2"]
