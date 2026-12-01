"""Shareable trace bundles (DESIGN.md §8 M5).

Package a recorded run — its Run row, events, snapshots, and every referenced blob — into a
single portable zip, so a failing run can be handed to someone else who can replay and fork
it. Import drops it into any TraceStore; because blobs are content-addressed, the event/
snapshot references stay valid. Stdlib-only (`zipfile`), so this lives in the core.
"""

from __future__ import annotations

import json
import os
import re
import zipfile
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote, quote_plus

from ..model import Event, Run, Snapshot
from ..store.base import TraceStore
from ..store.local import LocalStore

BUNDLE_VERSION = 1

# Environment variables that look like credentials. A name is split into words on anything
# that isn't a letter or digit, and matches when a word is one of _SECRET_WORDS or ends in one
# of _SECRET_SUFFIXES. OPENAI_API_KEY, GITHUB_TOKEN, PGPASSWORD and SERVICE_APIKEY match;
# KEYBOARD_LAYOUT and TOKENIZERS_PARALLELISM don't.
_SECRET_WORDS = frozenset({"KEY", "APIKEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD"})
_SECRET_SUFFIXES = ("PASSWORD", "PASSWD", "SECRET", "TOKEN", "APIKEY")
_MIN_SECRET_LEN = 8  # shorter values are too likely to match ordinary text


class SecretLeakError(RuntimeError):
    """Raised when a bundle about to be exported contains a secret's value."""


def _looks_like_credential(name: str) -> bool:
    words = re.split(r"[^A-Z0-9]+", name.upper())
    return any(word in _SECRET_WORDS or word.endswith(_SECRET_SUFFIXES) for word in words)


def _forms(value: str) -> set[bytes]:
    """The ways `value` can sit in a stored payload.

    That is as it is, inside a JSON string (quotes and backslashes escaped), and URL-encoded
    as in a query string or a form body.

    Args:
        value: The secret's value.

    Returns:
        Each form, as bytes.
    """
    forms = {
        value,
        json.dumps(value)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        quote(value),
        quote(value, safe=""),
        quote_plus(value),
    }
    return {form.encode("utf-8") for form in forms}


def _secret_values(secrets: Iterable[str], scan_env: bool) -> dict[bytes, str]:
    """Map every form of each secret value to a label that is safe to print.

    Args:
        secrets: Values to look for, given by the caller.
        scan_env: Whether to also look for credential-looking environment variables' values.

    Returns:
        Each form of each value, with its label.
    """
    found: dict[bytes, str] = {}
    if scan_env:
        for name, value in os.environ.items():
            if _looks_like_credential(name) and len(value) >= _MIN_SECRET_LEN:
                for form in _forms(value):
                    found.setdefault(form, f"the value of ${name}")
    for value in secrets:
        if value:
            for form in _forms(value):
                found[form] = "a value passed in `secrets`"
    return found


def _refuse_if_secret(run_id: str, where: str, data: bytes, secrets: dict[bytes, str]) -> None:
    for value, label in secrets.items():
        if value in data:
            raise SecretLeakError(
                f"refusing to export run {run_id}: {label} appears in {where}. "
                "A bundle is meant to be shared, so remove the secret from the recording, or "
                "pass scan_env=False (CLI: --no-secret-scan) to export anyway."
            )


def export_bundle(
    run_id: str,
    path: str | Path,
    store: TraceStore | None = None,
    *,
    secrets: Iterable[str] = (),
    scan_env: bool = True,
) -> Path:
    """Write `run_id` (events + snapshots + referenced blobs) to a zip bundle at `path`.

    Recording strips auth headers and credential query parameters, but not request or
    response bodies or URL paths. This is the backstop for those: before anything is
    written, the bundle is searched for the value of every credential-looking environment
    variable and of each string in `secrets`, and the export is refused (`SecretLeakError`)
    if one is found. A value is found as it is, JSON-escaped, or URL-encoded; base64 or a
    value split across fields is not. It can only find values it is given, so a secret that
    isn't in the exporting environment has to be passed in `secrets`. `scan_env=False` skips
    the environment.

    Args:
        run_id: The run.
        path: The bundle to write.
        store: The trace store; the local one by default.
        secrets: Values to refuse to export, beyond the environment's.
        scan_env: Whether to look for the environment's credential-looking values.

    Returns:
        The bundle's path.
    """
    store = store or LocalStore()
    run = store.get_run(run_id)
    events = store.events(run_id)
    snaps = store.snapshots(run_id)

    blob_ids: set[str] = set()
    for ev in events:
        blob_ids.update(ref for ref in (ev.input_ref, ev.output_ref) if ref)
    blob_ids.update(s.state_ref for s in snaps)

    manifest = {
        "bundle_version": BUNDLE_VERSION,
        "run": asdict(run),
        "events": [asdict(e) for e in events],
        "snapshots": [asdict(s) for s in snaps],
    }
    manifest_json = json.dumps(manifest, indent=2)
    blobs = {blob_id: store.get_blob(blob_id) for blob_id in sorted(blob_ids)}

    values = _secret_values(secrets, scan_env)
    if values:
        _refuse_if_secret(run_id, "the run's metadata", manifest_json.encode("utf-8"), values)
        where = {s.state_ref: f"the snapshot after event {s.after_seq}" for s in snaps}
        for ev in events:
            if ev.output_ref:
                where[ev.output_ref] = f"the output of event {ev.seq}"
            if ev.input_ref:
                where[ev.input_ref] = f"the input of event {ev.seq}"
        for blob_id, data in blobs.items():
            _refuse_if_secret(run_id, where.get(blob_id, "a stored payload"), data, values)

    path = Path(path)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", manifest_json)
        for blob_id, data in blobs.items():
            z.writestr(f"blobs/{blob_id}", data)
    return path


def import_bundle(path: str | Path, store: TraceStore | None = None) -> str:
    """Load a bundle into `store` and return the run id.

    Blobs are re-stored by content, so their ids must match the manifest's references.

    Args:
        path: The bundle.
        store: The trace store; the local one by default.

    Returns:
        The run's id.

    Raises:
        ValueError: If the bundle's version is unsupported, or a blob doesn't match its id.
    """
    store = store or LocalStore()
    with zipfile.ZipFile(path) as z:
        manifest = json.loads(z.read("manifest.json"))
        if manifest.get("bundle_version") != BUNDLE_VERSION:
            raise ValueError(f"unsupported bundle_version: {manifest.get('bundle_version')}")
        for name in z.namelist():
            if name.startswith("blobs/"):
                blob_id = name.split("/", 1)[1]
                restored = store.put_blob(z.read(name))
                if restored != blob_id:
                    raise ValueError(f"blob id mismatch on import: {blob_id} != {restored}")

    store.create_run(Run(**manifest["run"]))
    for ev in manifest["events"]:
        store.append_event(Event(**ev))
    for snap in manifest["snapshots"]:
        store.put_snapshot(Snapshot(**snap))
    store.commit()
    return str(manifest["run"]["run_id"])
