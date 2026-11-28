"""Trace bundles: a recorded run exports to a portable zip and imports into a *different*
store — where it remains replayable and forkable. Content-addressed blobs keep the event
references valid across the move."""

from __future__ import annotations

import kinescope
from kinescope.store.local import LocalStore


@kinescope.tool
def add(a, b):
    return a + b


def _agent():
    state = {"acc": 0}
    kinescope.snapshot(state, "start")
    x = add(2, 3)
    state["acc"] = x
    kinescope.snapshot(state, "after")
    return x


def test_bundle_roundtrips_into_a_fresh_store_and_replays(tmp_path):
    src = LocalStore(tmp_path / "src")
    with kinescope.record("b", store=src) as rec:
        out1 = _agent()

    bundle = tmp_path / "run.zip"
    kinescope.export_bundle(rec.run_id, bundle, store=src)
    assert bundle.exists() and bundle.stat().st_size > 0

    dst = LocalStore(tmp_path / "dst")  # a clean, separate store
    run_id = kinescope.import_bundle(bundle, store=dst)

    assert run_id == rec.run_id
    assert len(dst.events(run_id)) == len(src.events(rec.run_id))
    assert len(dst.snapshots(run_id)) == len(src.snapshots(rec.run_id))

    # the imported run replays deterministically from the fresh store
    with kinescope.replay(run_id, store=dst) as rep:
        out2 = _agent()
    assert out1 == out2 == 5
    assert rep.divergences == []


def test_imported_bundle_is_forkable(tmp_path):
    src = LocalStore(tmp_path / "src")

    @kinescope.tool
    def classify(temp):
        return "cold" if temp < 50 else "warm"

    def agent():
        return classify(add(10, 20))  # add → 30 → "cold"

    with kinescope.record("f", store=src) as rec:
        assert agent() == "cold"

    bundle = tmp_path / "run.zip"
    kinescope.export_bundle(rec.run_id, bundle, store=src)
    dst = LocalStore(tmp_path / "dst")
    run_id = kinescope.import_bundle(bundle, store=dst)

    # fork the imported run: override add's result so classify flips
    with kinescope.fork(run_id, at=0, override={"output": 99}, store=dst) as br:
        assert agent() == "warm"
    assert dst.get_run(br.run_id).parent_run_id == run_id


def test_bundle_rejects_unknown_version(tmp_path):
    import zipfile

    import pytest

    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("manifest.json", '{"bundle_version": 999, "run": {}, "events": []}')
    with pytest.raises(ValueError):
        kinescope.import_bundle(bad, store=LocalStore(tmp_path / "dst"))


# --- export refuses a bundle that holds a secret ----------------------------

ENV_SECRET = "sk-live-0123456789abcdef"


def _record_call(store, *, request_json=None, response_json=None):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response_json or {"ok": True})

    with kinescope.record("leaky", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(handler))
        client.post("https://x.test/v1/thing", json=request_json or {"q": "hello"})
    return rec.run_id


def test_export_refuses_a_bundle_holding_an_env_secret(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setenv("FAKE_SERVICE_API_KEY", ENV_SECRET)
    store = LocalStore(tmp_path / ".kinescope")
    run_id = _record_call(store, request_json={"auth": {"key": ENV_SECRET}})  # a key in the body
    out = tmp_path / "run.zip"

    with pytest.raises(kinescope.SecretLeakError) as err:
        kinescope.export_bundle(run_id, out, store)

    message = str(err.value)
    assert "FAKE_SERVICE_API_KEY" in message
    assert "event 0" in message
    assert ENV_SECRET not in message  # the error must not leak what it found
    assert not out.exists()


def test_export_refuses_an_explicit_secret(tmp_path):
    import pytest

    store = LocalStore(tmp_path / ".kinescope")
    run_id = _record_call(store, response_json={"echo": "hunter2-hunter2"})
    with pytest.raises(kinescope.SecretLeakError, match="secrets"):
        kinescope.export_bundle(run_id, tmp_path / "run.zip", store, secrets=["hunter2-hunter2"])
    assert not (tmp_path / "run.zip").exists()


def test_export_with_scan_disabled_writes_the_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SERVICE_API_KEY", ENV_SECRET)
    store = LocalStore(tmp_path / ".kinescope")
    run_id = _record_call(store, request_json={"auth": {"key": ENV_SECRET}})
    out = kinescope.export_bundle(run_id, tmp_path / "run.zip", store, scan_env=False)
    assert out.exists()


def test_short_or_unrelated_env_values_are_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_TOKEN", "abc")  # too short to be a credential
    monkeypatch.setenv("KEYBOARD_LAYOUT", "us-international")  # "KEY" is not its own word here
    store = LocalStore(tmp_path / ".kinescope")
    run_id = _record_call(store, request_json={"q": "abc us-international"})
    assert kinescope.export_bundle(run_id, tmp_path / "run.zip", store).exists()


def test_cli_export_refuses_and_names_the_variable(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from kinescope.cli import app

    monkeypatch.setenv("FAKE_SERVICE_API_KEY", ENV_SECRET)
    root = tmp_path / ".kinescope"
    run_id = _record_call(LocalStore(root), request_json={"auth": ENV_SECRET})
    out = tmp_path / "run.zip"
    runner = CliRunner()

    refused = runner.invoke(app, ["export", run_id, str(out), "--store", str(root)])
    assert refused.exit_code == 1
    assert "FAKE_SERVICE_API_KEY" in refused.output
    assert ENV_SECRET not in refused.output
    assert not out.exists()

    allowed = runner.invoke(
        app, ["export", run_id, str(out), "--store", str(root), "--no-secret-scan"]
    )
    assert allowed.exit_code == 0
    assert out.exists()


def test_export_finds_a_secret_that_json_escaping_changed(tmp_path, monkeypatch):
    import pytest

    tricky = 'pa"ss\word-0123456789'  # a quote and a backslash: stored JSON escapes both
    monkeypatch.setenv("PGPASSWORD", tricky)
    store = LocalStore(tmp_path / ".kinescope")
    run_id = _record_call(store, request_json={"conn": {"password": tricky}})
    with pytest.raises(kinescope.SecretLeakError, match="PGPASSWORD"):
        kinescope.export_bundle(run_id, tmp_path / "run.zip", store)


def test_export_finds_a_form_encoded_secret(tmp_path, monkeypatch):
    import httpx
    import pytest

    secret = "p@ss word/0123456789"  # url-encoding changes @, the space and the slash
    monkeypatch.setenv("SERVICE_APIKEY", secret)
    store = LocalStore(tmp_path / ".kinescope")
    with kinescope.record("form", store=store) as rec:
        client = kinescope.http_client(
            inner=httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
        )
        client.post("https://x.test/oauth", data={"grant": "x", "credential": secret})
    with pytest.raises(kinescope.SecretLeakError, match="SERVICE_APIKEY"):
        kinescope.export_bundle(rec.run_id, tmp_path / "run.zip", store)
