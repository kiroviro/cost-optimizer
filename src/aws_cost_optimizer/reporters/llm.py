"""LLM reporter — streams Claude's analysis to the terminal."""
from __future__ import annotations

import json

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel

from aws_cost_optimizer.reporters.terminal import render_data_gaps

console = Console()


def stream_analysis(
    system_prompt: str,
    user_prompt: str,
    model: str,
    api_key: str,
    max_tokens: int = 2048,
    data_gaps: list[str] | None = None,
) -> None:
    """Stream Claude's analysis to the terminal, rendered as Markdown.

    Uses Rich Live to update a Markdown panel in-place as tokens arrive,
    so the user sees formatted output rather than raw markdown syntax.
    Sources that failed are listed first: the analysis is built without them.
    """
    from anthropic import Anthropic  # imported here to keep startup fast

    client = Anthropic(api_key=api_key)

    render_data_gaps(data_gaps)
    console.print(f"[dim]Model: {model} — streaming…[/dim]\n")

    full_text = ""
    with Live(
        Panel(Markdown(""), title="[bold cyan]AI Cost Analysis[/bold cyan]"),
        console=console,
        refresh_per_second=8,
    ) as live:
        with client.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        ) as stream:
            for chunk in stream.text_stream:
                full_text += chunk
                live.update(
                    Panel(
                        Markdown(full_text),
                        title="[bold cyan]AI Cost Analysis[/bold cyan]",
                    )
                )

    console.print()


def render_analysis_json(
    system_prompt: str,
    user_prompt: str,
    model: str,
    api_key: str,
    max_tokens: int = 2048,
    data_gaps: list[str] | None = None,
) -> None:
    """Collect the full response and print as JSON (for --output json)."""
    from anthropic import Anthropic

    client = Anthropic(api_key=api_key)

    response = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )
    text = next((b.text for b in response.content if b.type == "text"), "")

    print(json.dumps({
        "schema_version": 1,
        "model": model,
        "analysis": text,
        "data_gaps": data_gaps or [],
    }, indent=2))
