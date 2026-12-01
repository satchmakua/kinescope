"""Kinescope — deterministic record-replay and counterfactual branching for AI agents.

Quickstart::

    import anthropic, kinescope

    def run_agent():
        client = anthropic.Anthropic(http_client=kinescope.http_client())
        return client.messages.create(model="claude-opus-4-8", max_tokens=64,
                                       messages=[{"role": "user", "content": "hi"}])

    with kinescope.record("demo") as rec:
        run_agent()

    with kinescope.replay(rec.run_id) as rep:
        run_agent()          # returns the recorded completion; no network call
    assert not rep.divergences
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ._version import __version__
from .branch import fork
from .diff import diff_snapshots, json_diff
from .engine import async_http_client, http_client, patch, record, replay, snapshot
from .export import (  # otel imported lazily, when called
    SecretLeakError,
    export_bundle,
    export_otel,
    import_bundle,
)
from .intercept import instrument_tools, tool
from .model import Event, Run, Snapshot
from .session import DivergenceError, Session, active_session
from .store import LocalStore, TraceStore


def ui(
    run_id: str,
    store: TraceStore | None = None,
    agent: Callable[[], Any] | None = None,
    default_override: dict[str, Any] | None = None,
) -> None:
    """Launch the timeline TUI (lazily imports the optional `textual` extra).

    Pass `agent` (a zero-arg callable that re-runs your agent) to enable fork-and-run.

    Args:
        run_id: The run to open.
        store: The trace store; the local one by default.
        agent: Re-runs the agent, for forking from the TUI; None for view-only.
        default_override: The override the fork dialog starts with.
    """
    from .tui.app import run_tui

    run_tui(run_id, store=store, agent=agent, default_override=default_override)


__all__ = [
    "record",
    "replay",
    "fork",
    "http_client",
    "async_http_client",
    "patch",
    "tool",
    "instrument_tools",
    "snapshot",
    "ui",
    "export_otel",
    "export_bundle",
    "import_bundle",
    "json_diff",
    "diff_snapshots",
    "LocalStore",
    "TraceStore",
    "Session",
    "Event",
    "Run",
    "Snapshot",
    "DivergenceError",
    "SecretLeakError",
    "active_session",
    "__version__",
]
