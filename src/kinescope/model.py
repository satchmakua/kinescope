"""Core trace model: Event / Snapshot / Run, plus canonical hashing.

See DESIGN.md §4 ("The trace model & interception contract"). These types are the
load-bearing core — replay, branching, diffing, and divergence all depend on them
being correct and stable.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from time import time as _wall
from typing import Any, Literal

BoundaryKind = Literal["llm", "tool", "clock", "rng", "retrieval"]

# Headers stripped from STORED payloads (secrets must never hit disk). See §6.6.
REDACT_HEADERS = {"authorization", "x-api-key", "x-goog-api-key", "api-key", "cookie"}

# A request header whose name contains one of these is stripped too. Recording clients a
# library built (kinescope.patch()) means meeting auth headers nobody listed in advance:
# `proxy-authorization`, `x-openrouter-token`, `ocp-apim-subscription-key`, `x-hub-signature`.
# Deliberately broad: request headers are neither part of a call's identity nor served back
# on replay, so stripping one too many costs nothing.
REDACT_HEADER_FRAGMENTS = (
    "auth",
    "key",
    "token",
    "secret",
    "password",
    "cookie",
    "signature",
    "credential",
)

# Response headers that carry a credential back. Kept narrow: replay re-serves response
# headers, and ones like `x-ratelimit-remaining-tokens` are data, not secrets.
REDACT_RESPONSE_HEADERS = {"set-cookie"}

# Query parameters whose values are stripped from the stored URL and left out of a call's
# identity (some APIs take the key as `?key=`; a presigned URL carries a signature). Matched
# case-insensitively by exact name, not by pattern: these values leave the identity, so a
# broad match would make different calls look the same (`?page_token=` is a cursor, not a
# credential).
REDACT_QUERY_PARAMS = frozenset(
    {
        "key",
        "api_key",
        "apikey",
        "api-key",
        "access_token",
        "token",
        "auth_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "password",
        "secret",
        "sig",
        "signature",
        "x-amz-signature",
        "x-amz-security-token",
        "x-amz-credential",
        "x-goog-signature",
        "x-goog-credential",
    }
)


def new_run_id() -> str:
    """Lexicographically sortable run id: zero-padded ms epoch + random suffix.

    Returns:
        The id.
    """
    return f"{int(_wall() * 1000):013d}-{secrets.token_hex(2)}"


def _json_default(o: Any) -> Any:
    if isinstance(o, (bytes, bytearray)):
        return {"__b64__": __import__("base64").b64encode(bytes(o)).decode("ascii")}
    return str(o)


def canonical_bytes(payload: Any) -> bytes:
    """Deterministic JSON encoding used for hashing and content addressing.

    Args:
        payload: The value.

    Returns:
        The encoding.
    """
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default
    ).encode("utf-8")


def canon_hash(payload: Any) -> str:
    """BLAKE2b-256 of the canonicalized payload — the match key for replay (§4.2).

    Callers pass only the *identity* of a call (e.g. {method, url, body} for HTTP),
    deliberately excluding volatile fields like auth headers and request ids.

    Args:
        payload: The call's identity.

    Returns:
        The hash, as hex.
    """
    return hashlib.blake2b(canonical_bytes(payload), digest_size=32).hexdigest()


@dataclass(frozen=True, slots=True)
class Event:
    """One recorded boundary: an LLM or tool call, a clock read, a random value.

    Attributes:
        run_id: The run.
        seq: Its place in the process-global order, from 0.
        kind: llm, tool, clock, rng or retrieval.
        name: What was called.
        input_hash: The hash of the call's identity; empty for clock and rng.
        input_ref: The blob holding the full (redacted) input.
        output_ref: The blob holding the full output.
        status: ok, or error.
        ts_wall: The real wall time at record; replay never uses it.
        dur_ms: How long it took, in milliseconds.
        meta: The `gen_ai.*` metadata and the like.
    """
    run_id: str
    seq: int  # process-global order, 0-based
    kind: BoundaryKind
    name: str
    input_hash: str  # canon_hash of the call identity; "" for clock/rng
    input_ref: str | None  # blob id of the full (redacted) input payload
    output_ref: str | None  # blob id of the full output payload
    status: Literal["ok", "error"] = "ok"
    ts_wall: float = 0.0  # real wall time at record; never used by replay logic
    dur_ms: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Agent state stored after a step.

    Attributes:
        run_id: The run.
        after_seq: The step it follows.
        state_ref: The blob holding the state.
        label: A label for the timeline.
    """
    run_id: str
    after_seq: int
    state_ref: str
    label: str | None = None


@dataclass(slots=True)
class Run:
    """One recorded run, and what forked it.

    Attributes:
        run_id: The run's id.
        label: Its label.
        created_at: When it was created, as a Unix timestamp.
        status: recording, complete, error or diverged.
        parent_run_id: The run it was forked from, if any.
        forked_at_seq: The step it was forked at, if forked.
        overrides: The overrides it was forked with.
        sdk_versions: The Python and SDK versions it was recorded under.
        divergences: Each divergence found replaying it.
        capture: The capture kinds it was recorded with.
    """
    run_id: str
    label: str
    created_at: float
    status: Literal["recording", "complete", "error", "diverged"] = "recording"
    parent_run_id: str | None = None
    forked_at_seq: int | None = None
    overrides: list[dict[str, Any]] = field(default_factory=list)
    sdk_versions: dict[str, str] = field(default_factory=dict)
    divergences: list[dict[str, Any]] = field(default_factory=list)
    capture: list[str] = field(default_factory=list)  # capture kinds: clock/rng/uuid, httpx
