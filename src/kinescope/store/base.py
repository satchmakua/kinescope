"""The TraceStore port (DESIGN.md §6.6).

The core engine talks only to this interface, so a document-DB backend (MongoStore)
can drop in later without touching record/replay/branch.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from ..model import Event, Run, Snapshot


@runtime_checkable
class TraceStore(Protocol):
    """What a trace store keeps: runs, their events and snapshots, and content-addressed blobs."""
    def create_run(self, run: Run) -> None:
        """Store a new run.

        Args:
            run: The run.
        """
        ...
    def update_run(self, run: Run) -> None:
        """Store a run's latest state.

        Args:
            run: The run.
        """
        ...
    def get_run(self, run_id: str) -> Run:
        """Load a run.

        Args:
            run_id: The run's id.

        Returns:
            The run.
        """
        ...
    def list_runs(self) -> list[Run]:
        """List every run, newest first.

        Returns:
            The runs.
        """
        ...

    def append_event(self, ev: Event) -> None:
        """Store an event.

        Args:
            ev: The event.
        """
        ...
    def events(self, run_id: str) -> list[Event]:
        """Load a run's events, in order.

        Args:
            run_id: The run.

        Returns:
            The events.
        """
        ...

    def put_snapshot(self, snap: Snapshot) -> None:
        """Store a snapshot.

        Args:
            snap: The snapshot.
        """
        ...
    def snapshots(self, run_id: str) -> list[Snapshot]:
        """Load a run's snapshots, in order.

        Args:
            run_id: The run.

        Returns:
            The snapshots.
        """
        ...

    def put_blob(self, data: bytes | Any) -> str:
        """Store a blob by content; storing the same content twice keeps one copy.

        Args:
            data: Bytes, or a value to encode canonically first.

        Returns:
            The blob's id.
        """
        ...
    def get_blob(self, blob_id: str) -> bytes:
        """Load a blob.

        Args:
            blob_id: The blob's id.

        Returns:
            Its bytes.
        """
        ...

    def commit(self) -> None:
        """Flush buffered writes durably. Called when a record/replay session closes."""
