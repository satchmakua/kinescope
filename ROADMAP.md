# ROADMAP — Kinescope

The milestone checklist.

**Rules of the road:**
- Each milestone is an **independently runnable** slice — something actually testable
  end-to-end, not an internal-only refactor.
- Every milestone ends with explicit **Test** steps: what to do and what should
  happen. These are the acceptance criteria.
- Build **top-down**: a thin end-to-end slice first, then deepen. Counts and scopes
  are budgets, not promises — split a milestone if it grows too big.
- Check a box **only after its Test passes**.

See [DESIGN.md](DESIGN.md) for the full rationale behind each milestone.

---

## Phase 0 — Walking skeleton

- [x] **M0 — Skeleton & it runs.** The deterministic record→replay loop end-to-end on
  the simplest agent: an `httpx`-transport shim captures one Anthropic `messages.create`
  to a local SQLite + content-addressed blob store; `kinescope.replay()` re-runs the agent
  returning the recorded completion with no network; `kinescope ls`/`show` inspect it.
  Lint/typecheck/tests wired up.
  **Test:** `python examples\record_demo.py` → prints a run id and "replayed: identical";
  `pytest` → green; `kinescope ls` → shows the run. _(verified)_

## Phase 1 — The full nondeterministic frontier

- [x] **M1 — Full boundary capture + ordering + divergence.** Added the `@kinescope.tool`
  decorator and `instrument_tools(registry)`; opt-in scoped monkeypatch of clock/RNG/UUID
  (`time`, `random`, `uuid`) via `record(capture=...)`; **async** transport sibling
  (`async_http_client`); **SSE streaming** capture & re-materialization; a real divergence
  detector (strict/warn/off) covering input/kind/extra/missing mismatches; nested
  boundaries inside a tool are suppressed. Replays a multi-step tool-using agent
  deterministically.
  **Test:** `python examples\tool_agent.py` → records a tool + clock + RNG + LLM agent and
  replays it identically with 0 divergences; `pytest` → green (tools, stdlib, async,
  streaming, divergence). _(verified)_

- [x] **M2 — State snapshots & diffs.** `kinescope.snapshot(state)` + optional auto-snapshot
  after each LLM event (`record(snapshot=...)`); content-addressed dedup of snapshots; lazy
  RFC 6902-shape JSON diff (`kinescope.json_diff` / `diff_snapshots`); `kinescope diff <id> a b`
  shows the state delta using the nearest preceding snapshots. Snapshot is a no-op on replay.
  **Test:** `python examples\stateful_agent.py` → records a state-mutating agent, replays it
  identically, and prints the per-step diff; `kinescope diff <id> 0 1` prints add/replace ops;
  `pytest` → green (dedup, diff, auto-snapshot). _(verified)_

## Phase 2 — The novel hook

- [x] **M3 — Branching (counterfactual).** `kinescope.fork(run_id, at=k, override={"output": …})`:
  copies events `0..k-1`, swaps event `k`'s output for the override, replays that prefix, then
  flips to **live** for `seq > k`, recording a new child run (`parent_run_id`, `forked_at_seq`,
  `overrides`). Works for tool / LLM / clock / RNG fork points. Branches are themselves
  replayable; `kinescope ls` shows the lineage. (CLI `record`/`replay`/`fork -- <cmd>` now shipped
  too — see the hardening section — via the in-process agent runner in `src/kinescope/runner.py`.)
  **Test:** `python examples\fork_demo.py` → records a faulty-sensor agent ("cold"), forks at
  the sensor step, overrides the reading, and the live re-classify flips it to "warm"; the
  child is linked to its parent and re-replays identically. `pytest` → green (override + live
  tail, prefix determinism, replayable branch, LLM override, range check).

## Phase 3 — The product

- [x] **M4 — Timeline TUI + flagship demo.** A Textual three-pane app (`kinescope ui <id>` /
  `kinescope.ui(run_id, agent=...)`): steps list (fork/divergence markers) · detail (input/
  output/meta) · state diff vs. previous snapshot; ↑/↓ scrub, `f` fork-and-run-live. Captured
  a timeline screenshot ([docs/timeline.svg](docs/timeline.svg)); `examples/fork_demo_tui.py`
  is the interactive fork-and-fix.
  **Test:** `pytest tests/test_tui.py` (headless via Textual pilot) → scrubbing updates the
  detail/diff panes; `f` with an agent forks, creates a linked child, and the app switches to
  it; `f` without an agent warns instead of crashing. _(verified)_

## Phase 4 — Reach (stretch; pick by signal)

- [~] **M5 — Beyond v1.** OpenAI adapter (shipped as **H1**) ✓ · **OTel `gen_ai.*` span
  export** ✓ (`kinescope.export_otel` / `kinescope export-otel`) · **`MongoStore`** ✓
  (`kinescope[mongo]` — a document-DB backend; the same record/replay/fork engine runs against
  it unchanged, proving the `TraceStore` port generalizes; tested hermetically with mongomock) ·
  **shareable trace bundles** ✓ (`kinescope.export_bundle`/`import_bundle`, `kinescope export`/`import`:
  zip a run's events+snapshots+blobs; imports into any store and stays replayable/forkable —
  stdlib-only) · **CLI agent runner** ✓ (`kinescope record`/`replay`/`fork -- python agent.py`
  via `src/kinescope/runner.py`) · **Gemini adapter** ✓ (a third provider, different wire shape;
  `src/kinescope/adapters/gemini.py`). Remaining: minimal web timeline (deprioritized vs. the TUI).
  **Test:** `pytest tests/test_otel.py tests/test_mongo.py tests/test_bundle.py
  tests/test_runner.py tests/test_gemini.py` → green. _(verified)_

---

## Real use (added 2026-11-28)

From here on, Kinescope gets put to work on real workloads before it gets new features. A
milestone in this section is done when three things hold. The tool runs on a real workload
on a schedule, not in a demo script. Nothing load-bearing is mocked: recorded fixtures are
fine only when a live run made them and can remake them. And a result from that use is
published here. It's part of one plan across my tools. Shared plumbing comes first: gatecheck
on httpx with a public API, `kinescope.patch()`, whole applications as gatecheck targets, and
probability and command graders. Then Sooth, my forecasting bot, and Countercheck, my
store-chatbot checker, become the first hosts.

- [x] **K1 — `kinescope.patch()`.** Inside a session, record every `httpx.Client` and
  `httpx.AsyncClient` in the process, so libraries that build their own clients (litellm, the
  OpenAI and Anthropic SDKs) are recorded without `http_client()`. Redaction also strips the
  query parameters `key`, `api_key`, `access_token` and `token`, and an export refuses to
  write a bundle that still contains a configured key's value.
  **Test:** a litellm `acompletion` call and an `openai.AsyncOpenAI` call, neither built with
  `http_client()`, record and replay offline, and Sooth's model rotation runs under
  `patch()` and replays offline.
  *Done 2026-11-28 (0.0.4, ADR-0003).* Both library tests are in
  `tests/test_patch_libraries.py`. Sooth's rotation recorded three calls across two models
  against a local stub and replayed them with the stub gone: same answers, no divergences,
  no API key on disk. The hook is where a client picks its transport, because litellm sends
  through its own aiohttp-backed transport and caches its clients, which the two simpler
  hooks would have missed. It is also a capture kind, so
  `kinescope record --capture httpx -- python agent.py` records a script as it is.
  *What it found for K2:* Sooth's news fetch and its Metaculus calls go through `requests`,
  which `patch()` can't see, so a whole run won't replay until those go through httpx or are
  wrapped as tools. Concurrent forecasts can also reorder between record and replay, which
  is flagged, not repaired.
- [ ] **K2 — Every Sooth run recorded.** Sooth's GitHub Actions runs record under `patch()`
  and upload each bundle encrypted (Sooth's repo is public).
  **Test:** a real tournament run's bundle replays offline to the same forecasts, and
  forking one question at its second model call works.
- [x] **K3 — Countercheck's checks recorded.** Each store check's bundle is kept with its
  report, so a disputed finding can be re-run.
  **Test:** a past check's grading replays offline to the same findings.
  *Done 2026-11-29 (on 0.0.4).* Every Countercheck check runs its model calls under
  `kinescope.record(..., capture=["httpx"])` and exports two bundles beside its report, one
  for writing the questions and one for grading the answers. A real check from 2026-11-26
  was graded live with its calls recorded, then graded again from the bundle with no key and
  nothing sent: the same finding (the store's assistant said 30 days to return, its refund
  policy says 14) and every grade the same. The grader's regression gate is a Kinescope
  bundle too, recorded through gatecheck's `--record`: on 2026-12-02 it replayed all 92
  graded answers with no divergences and no key. A finding a store owner disputes can be
  re-run from its bundle alone.
  *What it found:* Kinescope's active session isn't visible from gatecheck's worker threads,
  so code that asks `kinescope.active_session()` there sees none. Countercheck asks
  `gatecheck.recording.current()` as well. Found, not fixed.
- [ ] **K4 — One record/replay layer.** Toroid's `RecordedLLM` and Congruent's
  `ScriptedRewriter` move onto Kinescope bundles, and the old classes are deleted.
  **Test:** both repos' recorded tests pass on bundles a live run can regenerate.
- [ ] **K5 — pytest plugin.** A `kinescope` fixture that replays a named bundle, or records
  it with `--kinescope-record`. K4's two repos are its first users.
- [ ] **K6 — Newline-delimited stdio adapter.** For recording CLI agents speaking JSON over
  stdio. Witan needs it for its protocol cassettes.

**Kinescope and Weft.** Both record and replay, so the boundary is stated here. Kinescope
records what a Python program said and heard: model and tool I/O, byte for byte, and
forkable. Weft, in Wyrd, records what a run was allowed to do and did: grants, principals
and effects, in a verifiable hash chain. A Weft journal entry can cite a Kinescope bundle by
its hash. Neither takes over the other's job.

---

**North star:** a developer records a failing agent run, scrubs the timeline to the
step where it went wrong, forks-and-overrides that single decision, and watches the
branched run succeed — all reproduced bit-for-bit from one local trace. If that loop
feels effortless, Kinescope is good.

---

## Review-driven hardening — from *built* to *proven* (added 2026-06-28)

> Added after an external code review (captured in `../ai-docs/project_eval/`). M3
> branching — the differentiator — is now **done**; these items prove the abstraction
> generalizes and stress the determinism guarantee the whole product rests on.
> **Standing rule:** a milestone is checked only when it has produced **one real,
> captured, reproducible artifact**, not merely passing unit tests.

**Definition of Done — the "Sparkle Bar"** (applies to every milestone):
1. **Real artifact captured** — produced against reality, pinned at the top of the README with the exact reproduce command.
2. **Flagship demo in one screen** — the named demo shipped as a screenshot/gif.
3. **Stress-tested** — property-based + failure-path + one scale test on the invariant-critical core, not just happy-path units.
4. **Honest numbers** — CIs/bounds, a named baseline, an explicit "can't do" list.
5. **Cold-clone reproducible** — pinned deps, fixed seeds, one `make demo`, CI runs the real-or-recorded path.
6. **Polished** — no stray files, consistent docs, README opens with the artifact.
7. **Positioned** — one paragraph: who it's for, what it beats, why this not the obvious alternative.

**Hardening items (Kinescope-specific):**
- [x] **H1 — Promote the OpenAI adapter out of "stretch" (M5 → now).** It is the only real test that the event schema is genuinely **provider-agnostic** — the abstraction is unproven with one provider. *Accept:* an OpenAI `chat.completions` call records + replays through the same engine with **no core schema change**; a recorded fixture proves it offline. **Done:** provider normalizers live in `src/kinescope/adapters/` (dispatch by host, JSON-only, no SDK needed); the engine's only change was moving the hardcoded `gen_ai.system` into the adapter. The real `openai` 2.x SDK records+replays via `tests/fixtures/openai_chat.json` offline (`examples/openai_demo.py`, `tests/test_openai.py`); OpenAI `prompt/completion_tokens` normalize to the same `gen_ai.usage.*` as Anthropic's `input/output_tokens`.
- [x] **H2 — Determinism stress suite.** The product *is* correctness-of-replay — tested adversarially in `tests/test_stress.py`: sequential **async** boundaries replay deterministically; **concurrent** (`asyncio.gather`) boundaries are never silently wrong (identical-or-flagged); boundary **reordering** and **hidden nondeterminism** are flagged; a **randomized property** check (25 random agents) replays faithfully; a **10k-event** scale run reproduces exactly. Also found+fixed a perf bug (per-event SQLite commit) and pinned the contextvar/thread capture limit. *Accept:* all pass; throughput documented (~10k inline events record+replay in <1s; see PROGRESS). _(verified)_
- [x] **H3 — Ship the flagship gif (with M4).** The fork-and-fix gif leads the README; `make demo` reproduces the branched run offline. **Done:** `docs/timeline.gif` (recorded from `examples/fork_demo_tui.py` — fork the `sensor` step, downstream `classify` re-runs live and flips cold→warm) is embedded at the top of the README; the run reproduces offline via `python examples/fork_demo_tui.py` (and non-interactively via `examples/fork_demo.py`). _(gif recorded + embedded; a `make demo` target is the only leftover)_
- [x] **H4 — Reality-contact: one real live-key run.** Record a genuine model call once, commit the trace, and reproduce it offline. **Done:** `examples/live_record.py` records a real Anthropic (Haiku) call and commits `examples/fixtures/real_anthropic_run.zip`; `tests/test_real_run.py` imports it and replays **offline, 0 divergences** (skips cleanly if the bundle is absent). Bundle verified free of any `sk-ant-` token (auth redacted). _(OpenAI/Gemini still fixture-verified; a free Gemini key would extend this.)_
- [x] **H5 — CLI is a full tool + a third provider.** `kinescope record`/`replay`/`fork -- python agent.py` run an agent script in-process under a session (`src/kinescope/runner.py`); and `src/kinescope/adapters/gemini.py` adds Gemini — a materially different wire shape (model-in-URL) — proving the schema generalizes beyond OpenAI's cousinhood to Anthropic. _(both verified; `tests/test_runner.py`, `tests/test_gemini.py`)_

---

## Deferred / later (nice-to-have — the product is complete without these)

Ordered roughly by value. None of these are blockers; the core product + reach are done and verified.

- [x] **Live Gemini run.** **Done 2026-07-16.** `examples/fixtures/real_gemini_run.zip` is
  committed and `test_real_gemini_run_replays_offline` now passes — the suite has **no skips**.
  *Root cause of the earlier failures:* not quota exhaustion at all. The 429 body reported
  `limit: 0` for `gemini-2.0-flash`, and `gemini-2.5-flash` 404'd with "no longer available to
  new users" — the legacy flash models are **off the free tier**, so retrying them could never
  work. Pinned `gemini-3.1-flash-lite` (a concrete 3.x model with real free-tier quota) and it
  recorded first try. Lesson: read the 429 *body* — Google names the quota and its limit.
- [x] **Ollama run (local, free, no key).** **Done 2026-07-16** — `examples/live_ollama_record.py`
  records a real `qwen2.5:1.5b-instruct` call through the OpenAI SDK against Ollama's
  compatible endpoint and commits `examples/fixtures/real_ollama_run.zip`;
  `tests/test_real_run.py::test_real_ollama_run_replays_offline` reproduces it offline (0
  divergences, forbidden transport). `adapters/ollama.py` dispatches by Ollama's port (11434)
  and reuses the OpenAI parsing with `gen_ai.system="ollama"`. Kinescope now has **two** live
  real-run artifacts (hosted Anthropic + local Ollama). _Original note:_ Ollama is installed on the author's box;
  it serves an OpenAI-compatible endpoint at `http://localhost:11434/v1/chat/completions`.
  Point a client at it via `kinescope.http_client()`, record + replay. Add host-based dispatch so
  a `localhost` OpenAI-shaped call normalizes via the OpenAI adapter. Cheapest way to get a
  *second real live run* with zero cost.
- [ ] **Groq run (free tier, no card).** OpenAI-compatible API — another free live-run option;
  goes through the existing OpenAI adapter with a different `base_url`.
- [ ] **Live OpenAI run.** Same as the Anthropic real-run artifact, for OpenAI (needs a key).
- [ ] **Minimal web timeline.** The lone remaining M5 stretch — a browser view of the scrub/
  diff/fork loop. Deliberately deprioritized vs. the Textual TUI, which covers the demo.
- [ ] **`make demo` polish.** `Makefile` with `demo`/`test`/`lint` targets is committed; `make`
  isn't installed in the author's shell, so the plain `python examples/fork_demo.py` path is
  primary. (Consider a `just`/`uv run` alternative.)
