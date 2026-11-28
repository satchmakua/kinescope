"""The CLI entry-point runner: `kinescope record/replay/fork -- python agent.py` runs a user's
script in-process under a session so its boundaries are captured — turning the library into a
command-line tool."""

from __future__ import annotations

from typer.testing import CliRunner

import kinescope
from kinescope.cli import app
from kinescope.runner import run_script, split_command
from kinescope.store.local import LocalStore

AGENT = '''
import kinescope

@kinescope.tool
def add(a, b):
    return a + b

def main():
    print("RESULT", add(2, 3), add(4, 5))

if __name__ == "__main__":
    main()
'''


def _write_agent(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(AGENT)
    return str(script)


def test_split_command_strips_interpreter():
    assert split_command(["python", "a.py", "--x"]) == ("a.py", ["--x"])
    assert split_command(["a.py", "1"]) == ("a.py", ["1"])


def test_run_script_records_then_replays(tmp_path):
    script = _write_agent(tmp_path)
    store = LocalStore(tmp_path / ".kinescope")

    with kinescope.record("r", store=store) as rec:
        run_script(script, [])
    assert len(store.events(rec.run_id)) == 2  # two @tool calls captured from the script

    with kinescope.replay(rec.run_id, store=store) as rep:
        run_script(script, [])
    assert rep.divergences == []


def test_cli_record_replay_roundtrip(tmp_path):
    script = _write_agent(tmp_path)
    store = str(tmp_path / ".kinescope")
    cli = CliRunner()

    rec = cli.invoke(app, ["record", "--store", store, "--", "python", script])
    assert rec.exit_code == 0, rec.output
    assert "recorded run" in rec.output

    run_id = LocalStore(store).list_runs()[0].run_id
    rep = cli.invoke(app, ["replay", run_id, "--store", store, "--", "python", script])
    assert rep.exit_code == 0, rep.output
    assert "0 divergences" in rep.output


def test_cli_fork_from_command_line(tmp_path):
    script = _write_agent(tmp_path)
    store = str(tmp_path / ".kinescope")
    cli = CliRunner()

    cli.invoke(app, ["record", "--store", store, "--", "python", script])
    parent = LocalStore(store).list_runs()[0].run_id

    # override add(2,3)=5 at seq 0 → 999; the second add re-runs live
    forked = cli.invoke(
        app,
        ["fork", parent, "--at", "0", "--override", '{"output": 999}', "--store", store,
         "--", "python", script],
    )
    assert forked.exit_code == 0, forked.output
    assert "forked run" in forked.output

    runs = {r.run_id: r for r in LocalStore(store).list_runs()}
    child = next(r for r in runs.values() if r.parent_run_id == parent)
    assert child.forked_at_seq == 0


PLAIN_HTTPX_AGENT = '''
import os

import httpx


def handler(request):
    # A different answer every run: only a recording can reproduce it.
    return httpx.Response(200, json={"nonce": os.urandom(8).hex()})


def main():
    client = httpx.Client(transport=httpx.MockTransport(handler))
    print("RESULT", client.get("https://api.example.test/v1/ask").json()["nonce"])


if __name__ == "__main__":
    main()
'''


def test_cli_records_an_unmodified_script_with_capture_httpx(tmp_path):
    """`--capture httpx` records a script that has never heard of Kinescope, and `replay`
    re-applies it without being told."""
    script = tmp_path / "plain_agent.py"
    script.write_text(PLAIN_HTTPX_AGENT)
    root = str(tmp_path / ".kinescope")
    runner = CliRunner()

    rec = runner.invoke(
        app, ["record", "--store", root, "--capture", "httpx", "--", "python", str(script)]
    )
    assert rec.exit_code == 0, rec.output
    assert "(1 events)" in rec.output
    recorded = next(line for line in rec.output.splitlines() if line.startswith("RESULT"))

    run = LocalStore(root).list_runs()[0]
    assert run.capture == ["httpx"]

    rep = runner.invoke(app, ["replay", run.run_id, "--store", root, "--", "python", str(script)])
    assert rep.exit_code == 0, rep.output
    assert recorded in rep.output  # the recorded nonce, not a fresh one
    assert "0 divergences" in rep.output


def test_runs_record_the_kinescope_version(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")
    with kinescope.record("version", store=store) as rec:
        pass
    assert store.get_run(rec.run_id).sdk_versions["kinescope"] == kinescope.__version__
