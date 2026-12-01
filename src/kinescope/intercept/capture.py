"""The patches a session installs for its capture kinds: stdlib (clock/rng/uuid) and httpx.

`Run.capture` holds the kinds a run was recorded with, and replay and fork re-apply exactly
that set, so the boundary sequence stays aligned without the agent's code asking again.
"""

from __future__ import annotations

from ..session import Session
from .httpx_patch import HTTPX, HttpxPatcher
from .stdlib import StdlibPatcher


class CapturePatcher:
    """Installs and removes a run's capture: the stdlib patches and, if asked, httpx's.

    Args:
        session: The session the captured calls go through.
        capture: The capture kinds.
    """

    def __init__(self, session: Session, capture: list[str]) -> None:
        self._stdlib = StdlibPatcher(session, [kind for kind in capture if kind != HTTPX])
        self._httpx = HttpxPatcher(session) if HTTPX in capture else None

    def install(self) -> None:
        """Install the patches."""
        self._stdlib.install()
        if self._httpx is not None:
            self._httpx.install()

    def uninstall(self) -> None:
        """Remove the patches, in the reverse order."""
        if self._httpx is not None:
            self._httpx.uninstall()
        self._stdlib.uninstall()
