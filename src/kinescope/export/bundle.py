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

from ..model import Event, Run, Snapshot
from ..store.base import TraceStore
from ..store.local import LocalStore

BUNDLE_VERSION = 1

# Environment variables that look like credentials: KEY, TOKEN, SECRET, PASSWORD or PASSWD as
# a whole word of the name (OPENAI_API_KEY and GITHUB_TOKEN match; KEYBOARD_LAYOUT doesn't).
_SECRET_NAME = re.compile(r"(?:^|_)(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)(?:$|_)", re.IGNORECASE)
_MIN_SECRET_LEN = 8  # shorter values are too likely to match ordinary text


class SecretLeakError(RuntimeError):
    """Raised when a bundle about to be exported contains a secret's value."""


def _secret_values(secrets: Iterable[str], scan_env: bool) -> dict[bytes, str]:
    """Map each secret value to a label that is safe to print."""
    found: dict[bytes, str] = {}
    if scan_env:
        for name, value in os.environ.items():
            if _SECRET_NAME.search(name) and len(value) >= _MIN_SECRET_LEN:
                found.setdefault(value.encode("utf-8"), f"the value of ${name}")
    for value in secrets:
        if value:
            found[value.encode("utf-8")] = "a value passed in `secrets`"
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

    Recording already strips auth headers and key-like query parameters. This is the
    backstop for what that can't see, such as a key sent in a request body or echoed in a
    response: before anything is written, the bundle is searched for the value of every
    credential-looking environment variable and of each string in `secrets`, and the export
    is refused (`SecretLeakError`) if one is found. Only literal values are found, not
    encoded or split ones. `scan_env=False` skips the environment.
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
    """Load a bundle into `store` and return the run id. Blobs are re-stored by content, so
    their ids must match the manifest's references."""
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
