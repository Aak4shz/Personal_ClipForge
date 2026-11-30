# Phase 12  -  Batch, queue, dashboard: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship batch input, a job queue with pause/resume/priority, and a live dashboard with a tested counter invariant.

**Architecture:** Batch orchestrates the existing probe → plan → `run_job` pipeline in-process, once per video. Queue adds an additive `jobs.priority` column and drives pause/resume through the scheduler's between-clip checkpoint. Dashboard consumes the scheduler's existing callbacks and falls back to plain lines or JSON when not a TTY.

**Tech Stack:** Python 3.11, Typer, Rich, psutil, SQLite, pytest, mypy strict, ruff.

**Spec:** `docs/superpowers/specs/2026-11-29-phase12-batch-queue-dashboard-design.md`

## Global Constraints

- `completed + active + pending + failed + review = total` at every sample point.
- Schema version 2; migrations additive only.
- Non-TTY output is plain log lines; `--json-progress` emits one JSON object per line.
- `--no-dashboard` always works.
- Batch: one bad input must not touch another job's output folder.
- mypy strict, ruff line length 100, pytest green.
- Do not commit until the user supplies a date (backdate workflow).

## Review Focus

- Folder containing a non-video file: rejected individually, other videos still run.
- Two inputs with the same stem: distinct output folders, no cross-contamination.
- Pause set mid-clip: active clip finishes, remaining clips stay PENDING, job ends PAUSED.
- Piped stdout: no ANSI cursor control or `Live` frames.
- Dashboard counters at the last sample: still sum to total after failures/reviews.

---

### Task 1: Counter invariant helper

**Files:**
- Create: `src/clipforge/monitoring/counters.py`
- Test: `tests/unit/test_counter_invariant.py`

**Interfaces:**
- Produces: `counter_snapshot(total: int, completed: int, active: int, pending: int, failed: int, review: int) -> dict[str, int]`
- Produces: `assert_counter_invariant(total: int, completed: int, active: int, pending: int, failed: int, review: int) -> None`

- [ ] **Step 1: Write the failing test**

```python
def test_snapshot_sums_to_total():
    snap = counter_snapshot(10, 4, 1, 3, 1, 1)
    assert snap == {"total": 10, "completed": 4, "active": 1, "pending": 3, "failed": 1, "review": 1}
    assert sum(snap[k] for k in ("completed", "active", "pending", "failed", "review")) == 10

def test_violation_raises_runtime_error():
    with pytest.raises(RuntimeError, match="counter invariant"):
        assert_counter_invariant(10, 4, 1, 3, 1, 0)
```

- [ ] **Step 2: Run test, expect ImportError**
  `pytest tests/unit/test_counter_invariant.py -q`

- [ ] **Step 3: Implement the two functions; the assert sums the five states and names the counts in the error**

- [ ] **Step 4: Run test, expect PASS**

### Task 2: Schema v2 and queue repository helpers

**Files:**
- Modify: `src/clipforge/storage/schema.py`
- Modify: `src/clipforge/storage/repo.py`
- Test: `tests/integration/test_queue.py` (repo section)

**Interfaces:**
- Produces: `SCHEMA_VERSION = 2`; `jobs.priority INTEGER NOT NULL DEFAULT 0`
- Produces: `list_jobs(db_path: Path, states: Collection[str] | None = None) -> list[dict[str, object]]` (ordered `priority DESC, created_at ASC, id ASC`)
- Produces: `set_job_priority(db_path: Path, job_id: int, priority: int) -> None`

- [ ] **Step 1: Write failing tests: fresh DB has priority default 0; a v1-style DB (table without priority, `user_version=1`) gains the column after `init_schema` and reports version 2; `list_jobs` returns priority order**
- [ ] **Step 2: Run, expect failures**
- [ ] **Step 3: Add the column to `_SCHEMA_SQL`, bump the version, and add an idempotent `ALTER TABLE` guard in `init_schema` using `PRAGMA table_info(jobs)`**
- [ ] **Step 4: Add `list_jobs` and `set_job_priority`; run tests, expect PASS**

### Task 3: Scheduler pause checkpoint and invariant

**Files:**
- Modify: `src/clipforge/manager/scheduler.py`
- Test: `tests/integration/test_pause.py`

**Interfaces:**
- Consumes: `assert_counter_invariant` from Task 1.
- Produces: `run_job(...)` returns `JobResult(state=JobState.PAUSED)` when the job row is `PAUSED` before a clip.

- [ ] **Step 1: Write the failing test: fake encode/verify/quality; `on_clip_done` sets the job PAUSED after clip 1; assert clip 2 stays PENDING, the job row is PAUSED, and `JobResult.state` is PAUSED**
- [ ] **Step 2: Run, expect the job to run all clips**
- [ ] **Step 3: Before each boundary, `load_job`; if state is PAUSED, set `job_state = PAUSED` and break. After each clip, call the invariant with `active=0`, `pending=total-completed-failed-review`. Skip terminal recomputation when paused.**
- [ ] **Step 4: Run, expect PASS; run the existing scheduler/resume tests**

### Task 4: Dashboard module

**Files:**
- Create: `src/clipforge/monitoring/dashboard.py`
- Test: `tests/unit/test_dashboard.py`

**Interfaces:**
- Produces: `Dashboard(console: Console, total_clips: int, enabled: bool = True, json_progress: bool = False, no_dashboard: bool = False)`
- Produces: `start() -> None`, `on_clip_start(idx: int, total: int) -> None`, `on_clip_progress(idx: int, frame: ProgressFrame) -> None`, `on_clip_done(idx: int, state: str, size_bytes: int, error: str | None = None) -> None`, `close() -> None`
- Produces: `render_snapshot(...) -> dict[str, object]` used by tests and JSON mode.

- [ ] **Step 1: Write failing tests: plain mode prints `clip 1/3` and `done`; JSON mode prints one parseable object per event; `enabled=False` prints nothing; ETA is non-negative after a progress frame; counters in the snapshot satisfy the invariant**
- [ ] **Step 2: Run, expect ImportError**
- [ ] **Step 3: Implement: Rich `Live` only when `enabled and not no_dashboard and not json_progress and console.is_terminal`; otherwise `console.print` (plain) or `print(json.dumps(...))` (JSON). Vitals via psutil with `try/except`; refresh at most every 0.5 s.**
- [ ] **Step 4: Run, expect PASS**

### Task 5: Batch input expansion and command

**Files:**
- Create: `src/clipforge/cli/inputs.py`
- Modify: `src/clipforge/cli/commands/batch.py`
- Test: `tests/unit/test_inputs.py`, `tests/integration/test_batch.py`

**Interfaces:**
- Produces: `expand_inputs(paths: Sequence[Path], recursive: bool) -> tuple[list[Path], list[str]]` (accepted videos sorted; rejection messages)
- Produces: `batch.run(inputs: list[Path], output: Path | None, recursive: bool, yes: bool, duration: float, profile: str, no_dashboard: bool, json_progress: bool)`

- [ ] **Step 1: Write failing tests: a folder with two videos and a `.txt` yields two accepted and one rejection; `--recursive` finds a nested video; same-stem files get `_2` output folders; a 3-input batch with one bad file gives 2 complete jobs and 1 rejection, exit code 1, distinct output dirs**
- [ ] **Step 2: Run, expect failures**
- [ ] **Step 3: Implement `expand_inputs` (extensions: mp4, mkv, mov, avi, webm, m4v, ts, mpg, mpeg, flv, wmv, 3gp) and `batch.run` (probe → plan → `run_job` per video; per-video Dashboard; aggregate exit code; `--yes` required when stdin is not a TTY)**
- [ ] **Step 4: Run, expect PASS**

### Task 6: Queue command

**Files:**
- Modify: `src/clipforge/cli/commands/queue.py`
- Test: `tests/integration/test_queue.py` (command section)

**Interfaces:**
- Produces: `queue.run(action: str = "list", job_id: int | None = None, priority: int | None = None, output: Path | None = None)`
- Actions: `list` (default), `pause`, `resume`, `priority`.

- [ ] **Step 1: Write failing tests: `queue list` shows two jobs in priority order; `queue pause <id>` moves QUEUED → PAUSED and refuses terminal jobs; `queue priority <id> 5` reorders the list**
- [ ] **Step 2: Run, expect stub exit 2**
- [ ] **Step 3: Implement: list via `list_jobs`; pause via `set_job_state` after state validation; priority via `set_job_priority`; resume loads the job, validates PAUSED/INTERRUPTED, runs `prepare_resume` + `run_job` with a 10 s plan**
- [ ] **Step 4: Run, expect PASS**

### Task 7: Split flags, docs, full verification

**Files:**
- Modify: `src/clipforge/cli/commands/split.py`
- Modify: `Memory.md`, `Phases.md`
- Test: existing suite

**Interfaces:**
- Consumes: `Dashboard` from Task 4.
- Produces: `split --no-dashboard`, `split --json-progress`.

- [ ] **Step 1: Add the two flags; wire `Dashboard` callbacks; keep the existing `--json` summary unchanged**
- [ ] **Step 2: Run `pytest -q`, `mypy --strict`, `ruff check`; fix every failure**
- [ ] **Step 3: Update `Memory.md` (snapshot, log entry, phase table) and `Phases.md` (Phase 12 row + current status)**
- [ ] **Step 4: Re-run the full gates; report evidence**
