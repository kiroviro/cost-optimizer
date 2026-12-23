"""Tests for the LLM reporter — the Anthropic client is mocked, no API calls."""
import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import MagicMock

from aws_cost_optimizer.reporters.llm import render_analysis_json


def test_analysis_json_carries_data_gaps(monkeypatch):
    client = MagicMock()
    client.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="report")]
    )
    monkeypatch.setattr("anthropic.Anthropic", lambda api_key: client)
    gap = "CloudWatch metrics for rds unavailable (AccessDeniedException)"

    printed = io.StringIO()
    with redirect_stdout(printed):
        render_analysis_json("system", "user", "test-model", "test-key", 100, [gap])

    assert json.loads(printed.getvalue()) == {
        "schema_version": 1,
        "model": "test-model",
        "analysis": "report",
        "data_gaps": [gap],
    }
