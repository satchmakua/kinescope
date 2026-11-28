"""The patches a session installs for its capture kinds: stdlib (clock/rng/uuid) and httpx.

`Run.capture` holds the kinds a run was recorded with, and replay and fork re-apply exactly
that set, so the boundary sequence stays aligned without the agent's code asking again.
"""

from __future__ import annotations

from ..session import Session
from .httpx_patch import HTTPX, HttpxPatcher
from .stdlib import StdlibPatcher


class CapturePatcher:
    """Installs/uninstalls every patch a session's capture kinds call for."""

    def __init__(self, session: Session, capture: list[str]) -> None:
        self._stdlib = StdlibPatcher(session, [kind for kind in capture if kind != HTTPX])
        self._httpx = HttpxPatcher(session) if HTTPX in capture else None

    def install(self) -> None:
        self._stdlib.install()
        if self._httpx is not None:
            self._httpx.install()

    def uninstall(self) -> None:
        if self._httpx is not None:
            self._httpx.uninstall()
        self._stdlib.uninstall()
