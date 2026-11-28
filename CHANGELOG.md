# Changelog

## 0.0.3 (2026-11-28)

- **Recording from worker threads.** `LocalStore` shares one SQLite connection across
  threads behind a lock. Before this, a boundary crossed on any thread other than the one
  that opened the store failed with SQLite's same-thread error, so a harness that runs
  tasks on a thread pool couldn't be recorded. Found by recording a gatecheck run.
