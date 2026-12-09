# Phase 12  -  Batch, queue, dashboard: design

## Intent

Phase 11 closed every failure path for one video. Phase 12 scales the same
guarantees to a folder of videos and makes long runs observable while they
happen (Phases.md:434, M6).

## Goals

- `clipforge batch` accepts several files, folders, and `--recursive` scans,
  gives each video its own output folder, and keeps one bad file from touching
  another job.
- `clipforge queue` lists jobs with states, pauses and resumes work, and orders
  pending jobs by an explicit priority.
- A Rich `Live` dashboard shows progress, ETA from real encode speed, the
  current clip, attempt counters, size against budget, and system vitals.
- The counter invariant `completed + active + pending + failed + review = total`
  holds at every sample point.
- Piped output stays clean: plain log lines without a TTY, `--json-progress`
  for machines, `--no-dashboard` always available.

## Non-goals

- No daemon, no background queue worker. One process still owns one job at a
  time; `queue resume` runs the job synchronously like `resume`.
- No resource-based tuning (Phase 13). The dashboard displays vitals; it does
  not act on them.
- No new encoding strategies.

## Constraints

- RULE-02: milestone order. RULE-71: a `.part` never shows as done.
- RULE-74: `COMPLETED_WITH_ISSUES` stays honest at batch scale.
- RULE-22: database commit before filesystem mutation.
- RULE-66: completed clips are untouched except through explicit reprocess.
- Python 3.11+, Typer, Rich, psutil; mypy strict; ruff line length 100.
- Schema changes are additive; `PRAGMA user_version` moves to 2.

## Approaches considered

**Batch.** (a) Shell out to `split` once per file  -  simple but loses exit-code
aggregation and duplicates process startup. (b) Reuse the probe → plan →
`run_job` pipeline in-process  -  chosen: same guarantees, one process, accurate
aggregate exit code. Split's command body is not reused directly because it
prints a report and raises `typer.Exit`; batch keeps its own thin orchestration.

**Queue.** (a) A background worker that consumes the queue  -  rejected: no
daemon is a project constraint. (b) Synchronous state commands: `pause` flips a
running job to `PAUSED`, the scheduler notices between clips; `resume` runs the
existing resume path  -  chosen.

**Dashboard.** (a) Post-hoc report  -  rejected: the point is watching a long
run. (b) Rich `Live` wired to existing callbacks (`on_clip_start`,
`on_clip_progress`, `on_clip_done`) with a plain/JSON fallback  -  chosen.

## Decisions

- **Batch output layout:** `--output` is a root; each video goes to
  `<root>/<stem>/`, with `_2`, `_3` suffixes if stems collide. Without
  `--output`, each video goes to `./<stem>/` (same default as `split`).
- **Batch input expansion:** explicit files are accepted as given; folders are
  scanned for known video extensions; `--recursive` descends. Missing paths and
  unreadable files are rejected individually and reported, not fatal.
- **Batch confirmation:** without `--yes`, a plan is shown and confirmed; when
  stdin is not a TTY, `--yes` is required (clear `UsageError` otherwise).
- **Pause semantics:** cooperative, between clips. The active clip finishes;
  remaining clips stay PENDING; the job ends `PAUSED`. No mid-encode SIGSTOP.
- **Queue priority:** new additive `jobs.priority INTEGER NOT NULL DEFAULT 0`;
  `queue list` orders `priority DESC, created_at ASC, id ASC`. `queue priority
  <job_id> <n>` sets it.
- **Queue resume:** loads the job row, reuses `prepare_resume` and `run_job`
  (same path as `resume`), so a paused batch continues where it stopped.
- **Dashboard activation:** enabled only when stdout is a TTY, the config
  enables it, `--no-dashboard` is absent, and `--json-progress` is absent.
  Otherwise plain lines; `--json-progress` emits one JSON object per event.
- **ETA:** per clip from `ProgressFrame.speed`; whole job from elapsed time per
  finished clip × remaining clips. No historical estimates.
- **Counter invariant:** a single helper in `monitoring/counters.py`, called by
  the scheduler after every clip and by the dashboard on every sample. A
  violation raises `RuntimeError` (programming error, not user error).

## What is left to the builder

Exact Rich layout, colors, and refresh cadence; the batch option subset; test
fixtures. The interfaces and the pinned values are in the plan.
