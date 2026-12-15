# ClipForge Memory

| | |
|---|---|
| **Document** | Memory (living file), version 1.0 |
| **Purpose** | Cross-session project state: what is done, what is in progress, what is next |
| **Maintainer** | Whoever is working: Aakash or any agent |
| **Repo** | `Personal_ClipForge` (clone root) |
| **Remote** | `https://github.com/Aak4shz/Personal_ClipForge.git` |
| **Last updated** | 2026-12-02 |

**Start every session on this project by reading this file.** It is the fastest map of where things stand, and it is written to be read by the next session, the next model, or the next agent with no other context. Everything here is kept current on purpose; trust it, and keep it that way by updating it as you work.

Companion documents, in the order a new session should read them: this file, then [Rules.md](Rules.md) (binding conduct), then [Phases.md](Phases.md) (the current phase section), then [ARCHITECTURE.md](ARCHITECTURE.md) (the module being touched), then [PRD.md](PRD.md) (requirement IDs). [README.md](README.md) and [Design.md](Design.md) are reference material.

---

## 1. Session protocol

### 1.1 On session start

1. Read the snapshot in section 2. It says the phase in progress, the next action, and any blockers
2. Read Rules.md. It binds everything you are about to do
3. Read the current phase's section in Phases.md, including its done-when list
4. Claim the work in section 5 before writing any code, so a parallel session sees the claim
5. Check section 7 (gotchas) for anything the last session learned the hard way

### 1.2 Update triggers

Update this file at each of these moments, not on a timer and not only when a phase fully closes:

| Trigger | What to update |
|---|---|
| Work claimed | Section 5 (current work block) |
| A build table item from Phases.md is finished | Section 4 phase tracker row, if the phase advances |
| A phase's done-when list passes | Section 3 (new log entry), section 4 (status done with date), section 2 (snapshot) |
| The owner makes a decision | Section 6 (decisions log) |
| Something cost you time that the next session would not expect | Section 7 (gotchas) |
| A document is created or materially changed | Section 9 (document inventory) |
| Session ends mid-phase | Section 5 must state exactly where you stopped, down to the file and the failing test if any |

### 1.3 Log entry format

Section 3 entries follow this shape, newest first:

```text
### YYYY-MM-DD · short label
what: one to three lines, concrete
evidence: how it was verified (tests, commands, scanner output)
next: what this unblocks or points at
```

### 1.4 Rules for this file

- Append, never erase. Superseded entries stay and get marked
- Update it in the same commit as the work it describes, so git history and memory never disagree
- Write entries that survive out of context: file names, numbers, commands. "Made some progress on the CLI" is not an entry
- Keep the snapshot honest even mid-work. An in-progress phase says in progress, with what is left

## 2. Snapshot

*This block is rewritten every session. Read it first.*

| Field | Value |
|---|---|
| Project state | All 15 phases complete. GitHub tag `v1.0.0` points to `892a80d`. |
| Current phase | v1.0.0 shipped |
| Arch package | `1.0.0-2` builds from the checksum-verified `v1.0.0` tag archive. |
| Pending verification | Package-index dependency installation and a system-wide Arch install. |
| Last session | 2026-12-15. Published the tag and verified the tagged Arch build and extracted CLI. |

## 3. Completed work log

Newest first.

### 2026-12-15 · v1.0.0 tag and Arch package

what: pushed `v1.0.0` to GitHub and switched `PKGBUILD` to the tagged archive. Incremented `pkgrel` to `2` so the package supersedes the snapshot build.
evidence: archive commit ID matched `892a80d`; checksum verification, all four packaging tests, and `makepkg` passed with dependencies staged locally. The extracted package included the man page, license, and bash/zsh completions. Its CLI passed `--version`, `doctor`, a 10-second split, and deep verification outside the checkout. The package and logs are under `/tmp/clipforge-arch-v1.0.0.UYSkxT`.

### 2026-12-15 · v1.0.0 release verification

what: `resume` counts planned clips without saved rows, and the scheduler emits start events only for clips it processes. Extended the existing integration test to check both messages.
evidence: 313 tests passed. Ruff and strict mypy passed. Built the wheel from `834d610` plus the resume fix and installed it outside the checkout with locally staged runtime dependencies. On the 10-minute synthetic 1080p fixture with the fast profile and four threads, `Ctrl+C` interrupted after clip 1, `resume` processed the remaining 59, and deep verification passed. All 60 clips were within 4 MiB, with one successful encode each. SQLite, manifest, report, and on-disk SHA-256 hashes agreed. Temporary logs are under `/tmp/clipforge-wheel.e7h3mT`.
next: publish the verified tag, then update the Arch source checksum and verify the package against the tag.

### 2026-12-02 · Phase 15, Packaging

what: completed Phase 15 per the Phase 15 build table:
- `src/clipforge/__init__.py` and `pyproject.toml`: unified version at `1.0.0` using `[tool.setuptools.dynamic]` (`attr = "clipforge.__version__"`), added classifiers and URLs, and kept runtime dependencies free of dev tools
- `PKGBUILD`: added Arch Linux package recipe depending on system `ffmpeg` and Arch Python packages, installing `docs/clipforge.1`, `LICENSE` (`GPL-3.0-only`), and bash/zsh completions generated via Typer
- `docs/clipforge.1` and `src/clipforge/cli/main.py`: wrote full man page covering all 16 commands, flags, exit codes, and XDG paths; made `add_completion=True` explicit
- `CHANGELOG.md`, `README.md`, `Phases.md`, `PRD.md`, `ARCHITECTURE.md`: wrote `v1.0.0` changelog, documented `pipx`/`PKGBUILD`/completion/man page install, updated README status badge to `v1.0.0_stable`, and reconciled phase tracker lines
- `tests/unit/test_packaging.py`: added 4 tests covering `FR-CLI-04` completion/versioning, full CLI-to-man-page flag parity + `groff` validation, and `PKGBUILD` + `makepkg --printsrcinfo`

evidence: pytest 290 passed; mypy --strict 0 issues across `src/clipforge` + `tests/unit/test_packaging.py`; ruff check clean; clean wheel install into an isolated venv outside the repo verified zero dev-dep leaks, `clipforge doctor`, `clipforge probe`, and a full 10-minute 1080p30 `clipforge split` (60/60 clips <= 4 MiB, verified OK across manifest, SQLite, and disk).

next: commit and tag `v1.0.0` when ready.

### 2026-12-02 · Leftovers and Phase 14, Hardening

what: finished the 4 remaining CLI commands (`status`, `report`, `config`, `clean`), reporting/logging modules (`monitoring/logs.py`, `reporting/report.py`, `reporting/summary.py`, `cli/options.py`), security/durability fixes (`paths.py`, `hashing.py`, `manifest.py`, `db.py`, `repo.py`, `locks.py`, `probe.py`, `resume.py`, `split.py`, `scheduler.py`), and Phase 14 Hardening:
- `scripts/make_fixtures.sh`: synthetic FFmpeg 9 fixture matrix (1080p30/60, 4K, VFR, high-motion, low-light, HDR 10-bit, rotated 90, non-square SAR, audio none/mono/stereo/5.1/7.1, truncated, mid-corrupt TS, special-character filenames, optional 10m SM-4 fixture)
- Error and log audit: confirmed all CLI-facing errors carry `what`/`meaning`/`fix` (made `JobLockedError` inherit `UsageError`), rotating logs write `0600`/`0700`, and `append_attempt` + scheduler bound `stderr_tail` to 2048 UTF-8 bytes
- `tests/conftest.py`, `tests/unit/test_leftovers.py`, `tests/integration/test_cli_commands.py`, `tests/integration/test_hardening_matrix.py`: isolated test XDG paths from `~/.local`, tested all CLI commands, media edge-case matrix, and `SM-1`..`SM-7` acceptance contract
- Reconciled `README.md`, `ARCHITECTURE.md`, `Phases.md`, and `Memory.md` with zero em-dashes

evidence: pytest 286 passed (including `test_mvp_split_sixty_clips_full_run` SM-4, `test_hardening_media_matrix`, `test_acceptance_sm1_to_sm7_contract`); mypy --strict 0 issues in 72 source files; ruff check clean; real CLI end-to-end smoke run passed.

next: Phase 15 (Packaging).

### 2026-11-30 · Phase 13, Performance and diagnostics

what: completed Phase 13 per the Phase 13 build table:
- `monitoring/sampler.py`: `DiskFullError` now inherits from `FatalJobError` (exit 4); added `apply_ram_guard` (halves threads with floor 1 and caps `lag_in_frames` to 8 when available RAM < `max_ram_mb` or process RSS >= `max_ram_mb`) and thermal monitoring (`read_max_temperature_celsius`, `is_thermal_hot`, `wait_for_thermal_cooldown`) reading `/sys/class/thermal/thermal_zone*/temp`
- `encoding/builder.py` and `encoding/runner.py`: added `lag_in_frames` override, `use_vaapi` / `vaapi_device` (`vp9_vaapi` via `format=nv12,hwupload`), `detect_vaapi_device`, and `peak_ram_mb` polling in `run_encode`
- `cli/commands/doctor.py`: added optional `vp9_vaapi encoder` probe alongside `vaapi hwaccel`
- `manager/scheduler.py` and `cli/commands/split.py`: added `--hw-accel off|auto|vaapi` (default `off`) with automatic fallback to `libvpx-vp9` on missing/failing VAAPI, thermal pause before clip encode, RAM guard before each encode command, and runtime disk pause setting `JobState.PAUSED` before raising `DiskFullError`
- `cli/commands/benchmark.py` and `core/config.py`: implemented `clipforge benchmark` (synthetic 1080p30 sample under `XDG_STATE_HOME` or `--input`, Rich table + `--json` with run context per RULE-75) and `recommend_performance_settings` keeping built-in defaults intact (RULE-53)
- `tests/unit/test_phase13_guards.py`, `tests/integration/test_benchmark.py`, `tests/integration/test_resume.py`: added 11 new tests and updated runtime disk pause expectation to `DiskFullError` + `JobState.PAUSED`

evidence: pytest 273 passed; ruff check clean; mypy --strict 0 issues across 68 source files; hand-tested `clipforge doctor` and `clipforge benchmark` on host.

next: Phase 14 (Hardening).

### 2026-11-29 · Phase 12, Batch, queue, dashboard

what: completed Phase 12 per the Phase 12 build table:
- `cli/commands/batch.py`: batch split of many files and/or folders in one process; `--recursive` folder scans; per-video output `<root>/<stem>/` with `_2`, `_3` suffixes when stems collide; `--yes` required when stdin is not a TTY; per-input probe/plan/run so one bad file is reported and skipped without cross-contamination; aggregate exit code is `COMPLETED_WITH_ISSUES` when any input fails or is rejected (RULE-74)
- `cli/inputs.py`: `expand_inputs()` returns `(accepted, rejected)`; explicit files accepted as given, folder scans keep known video extensions, duplicates removed by resolved path, missing paths and empty folders rejected with reasons
- `cli/commands/queue.py`: `queue list` (Rich table ordered by priority), `queue pause <id>` (queued/processing/paused only, terminal jobs refused), `queue resume <id>` (same `prepare_resume` + `run_job` path as `resume`), `queue priority <id> --priority N`
- `monitoring/dashboard.py`: Rich `Live` dashboard with progress bar, ETA from measured encode speed, current clip, completed/failed/review counters, last clip size against the 4 MiB budget, and CPU/RAM/disk vitals from psutil; plain log lines when stdout is not a TTY; `--json-progress` emits one JSON object per line; `--no-dashboard` forces plain output
- `monitoring/counters.py`: `counter_snapshot()` and `assert_counter_invariant()`; the scheduler calls the invariant before writing job counts and before finishing a job, the dashboard calls it on every sample (FR-DASH-02, RULE-74)
- `manager/scheduler.py`: cooperative pause checkpoint before each clip; a PAUSED job row ends the loop with the active clip finished and remaining clips left PENDING; final state logic no longer overwrites PAUSED
- `storage/schema.py`: `SCHEMA_VERSION = 2`, additive `ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 0` migration for v1 databases
- `storage/repo.py`: `list_jobs()` with optional state filter, ordered `priority DESC, created_at ASC, id ASC`; `set_job_priority()` bumps `updated_at`; `load_job()` returns `priority`
- `cli/commands/split.py`: added `--no-dashboard` and `--json-progress`; the two JSON modes are mutually exclusive; plain per-clip lines replaced by the dashboard
- tests: `tests/unit/test_counter_invariant.py` (4), `tests/unit/test_dashboard.py` (6), `tests/unit/test_inputs.py` (6), `tests/integration/test_batch.py` (4), `tests/integration/test_pause.py` (1), `tests/integration/test_queue.py` (10)
- docs: `docs/superpowers/specs/2026-11-29-phase12-batch-queue-dashboard-design.md`, `docs/superpowers/plans/2026-11-29-phase12-batch-queue-dashboard.md`

evidence: pytest 262 passed; mypy --strict 0 issues in 110 files; ruff check clean

next: Phase 13 (Performance and diagnostics) - measured defaults, resource-aware tuning, diagnostics per Phases.md.

### 2026-11-28 · Phase 11, Recovery commands

what: completed Phase 11 per the Phase 11 build table:
- `cli/commands/retry.py`: re-runs failed (`--failed`) and/or review (`--needs-review --profile <p>`) clips, leaving completed clips untouched (RULE-66); input fingerprint check (RULE-26); exits with status matching JobResult
- `cli/commands/reprocess.py`: selective re-encode of clips by index (`--clip N` or `--clips A-B`); completed clips require `--force` guard (RULE-66); safe-replaces via verified `.part`; appends attempt row with type="reprocess" (RULE-24)
- `cli/commands/verify.py`: 3-way reconciliation comparing manifest.json, SQLite database, and on-disk files in a rich table; `--deep` runs full decode pass on completed clips; `--rebuild` repairs damaged clip rows from manifest and disk reality
- `cli/commands/cancel.py`: transitions jobs in PAUSED/INTERRUPTED states to CANCELLED; refuses terminal jobs; leaves existing clips intact on disk
- `cli/commands/probe.py`: added `--deep-scan` flag running frame-level decode to detect corrupt/truncated streams
- `tests/integration/test_recovery.py`: 15 integration tests covering all recovery commands, flags, edge cases, and safety guards

evidence: pytest 232 passed; mypy --strict 0 issues in 65 files; ruff check clean

next: Phase 12 (Batch, queue, dashboard): batch splitting, queue processing, and Rich live dashboard per Phases.md.

### 2026-11-28 · Phase 10, Fault tolerance

what: completed Phase 10 per the Phase 10 build table:
- `manager/classifier.py`: classifies every FFmpeg failure into one of four classes per FR-FT-04 (tunable/transient/permanent_clip/fatal_job); exit codes 137/143 are transient; permanent clip patterns (corrupt/truncated/invalid codec) never retried per RULE-14; fatal patterns (ffmpeg missing/permission denied) stop the job
- `manager/retry.py`: RetryBudget enforces RULE-15 caps (3 fault retries, 4 size attempts, 8 total encodes) with fixed 2/5/10 s delay schedule via next_fault_delay(); record_fault/record_size/record_encode helpers
- `manager/watchdog.py`: ProgressWatchdog stall detection per FR-FT-08 (tick on each progress frame; stalled after stall_seconds)
- `encoding/runner.py`: integrated stall detection into run_encode polling loop (replaces blocking proc.wait); kill ladder on stall
- `manager/scheduler.py`: encode-failure path now classifies via classify() before acting (RULE-11); never retries permanent/fatal errors (RULE-14); transient retries within caps (RULE-15)
- tests: tests/unit/test_classifier.py, tests/unit/test_counters.py, tests/unit/test_watchdog.py, tests/integration/test_kill.py, tests/integration/test_corrupt_region.py

evidence: pytest 217 passed; mypy --strict 0 issues in 65 files; ruff check clean

next: Phase 11 (Recovery commands): retry, reprocess, verify, cancel per Phases.md.

### 2026-11-26 · Phase 9, Resume and recovery

what: completed Phase 9 per the Phase 9 build table:
- `manager/scheduler.py`: graceful interrupt (first Ctrl+C cleans the active encode and removes orphan `.part`/passlog files, second Ctrl+C exits 130 immediately); resume path skips terminal-state clips without re-encoding (RULE-66), reconstructs their ClipResult from DB rows, and leaves completed clips' files untouched; existing clip rows not re-inserted on resume; `run_job` split into `run_job()` + `_run_job_locked()` with `JobLock(output_dir)` held for the job body; pre-flight `assert_disk_fit` plus runtime `free_bytes()` check before every clip
- `manager/recovery.py`: `prepare_resume(db_path, input_path, output_dir)`: loads job row, re-opens it PROCESSING, resets ENCODING/VERIFYING/RETRYING clips to PENDING, re-PENDING clips whose output file vanished, returns job id + pending clips in index order; `fingerprint_file()` SHA-256 of whole input
- `cli/commands/resume.py`: `run()` command: validates input, duplicate detection via `job_exists`, fingerprint guard (RULE-26) refusing modified input, `prepare_resume`, then runs `run_job` with `job_id`; handles `--deep-verify`; exit codes per `JobResult` state
- `manager/locks.py`: `JobLock` flock per output folder; `JobLockedError(message, meaning, fix)`; `duplicate_detected()` delegates to `job_exists`
- `monitoring/sampler.py`: `DiskFullError(message, meaning, fix)`, `estimate_needed_bytes`, `free_bytes`, `assert_disk_fit`
- tests: `tests/integration/test_resume.py`, `tests/integration/test_diskfull.py`, `tests/integration/test_duplicate.py`

evidence: pytest 186 passed; mypy --strict 0 issues in 62 files; ruff check clean

next: Phase 10 (Fault tolerance): classifier, counter wiring, retry schedule, watchdog integration, corruption handling per Phases.md.


what: completed Phase 7 per the Phase 7 build table:
- `optimizer/quality.py`: Tier 0 ffprobe validity alias to `verify_clip` (size, WebM/VP9/Opus, resolution, duration within 1-frame tolerance per FR-SPL-08); Tier 1 SSIM/PSNR filter passes with `--quality-sample` sampling; Tier 2 VMAF with clean demotion to SSIM when libvmaf absent (FR-OPT-08..10)
- `optimizer/ladder.py`: `--on-oversize fail|fps|downscale/both` degradation ladder: FPS halving (>=48 fps sources), one-step downscale preserving aspect ratio with even dimensions; all steps recorded in `ClipResult.degradation` (FR-OPT-12)
- `encoding/verify.py`: extended `ClipVerification`/`verify_clip` with `timing_mismatch`, `width`, `height`, `expected_fps`, `expected_width`, `expected_height`
- `manager/scheduler.py`: wires `verify_clip` (mockable for unit tests) with `check_quality_gate`; timing mismatch retries as transient fault then NEEDS_REVIEW; quality gate failure invokes under-use recovery at crf-4 (FR-OPT-11), else marks NEEDS_REVIEW with file kept intact (RULE-45/74); `COMPLETED_WITH_ISSUES` state with exit code 1
- `cli/commands/split.py`: added `--on-oversize`, `--quality-metric`, `--quality-sample` CLI options with validation; JSON report includes degradation and quality fields
- `encoding/builder.py`: `build_clip_command` passes `scale_dimensions`/`target_fps` through to `-vf` filters for degradation
- `optimizer/__init__.py`: exports ladder and quality types
- tests: `tests/unit/test_quality.py` (11 tests), `tests/unit/test_ladder.py` (8 tests), `tests/unit/test_scheduler.py` (3 new: quality gate failure/NEEDS_REVIEW, under-use retry, timing mismatch), `tests/integration/test_quality_ladder.py` (3 tests with real ffmpeg/VP9 encodes)

evidence: pytest 141 unit + 25 integration passed (166 total passing for new/modified suite; 141 unit before integration), mypy strict 0 issues in 54 files, ruff check and format clean. All 5 new scheduler tests pass, including mock-interop with `verify_clip` patched by unit tests.

next: Phase 8 (Persistence): SQLite, schema, repository, manifest per Phases.md.

- `probe/ffprobe.py`: ffprobe wrapper using argument-list subprocess (RULE-05), filename defense with `--` (RULE-06), typed `FFprobeError` for every failure mode; `run_ffprobe()` returns parsed JSON format+streams
- `probe/metadata.py`: `ProbeData` with `VideoStreamInfo` (30+ fields: resolution, pix_fmt, color triplet, both FPS as Fractions, VFR flag), `AudioStreamInfo` (sample_rate, channels, layout), `FormatInfo`; `normalize()` pure function for unit testing (RULE-34)
- `probe/compatibility.py`: line-by-line verdicts (preserved/converted) for container, video, audio streams against fixed target codecs (libvpx-vp9, libopus, webm)
- `cli/commands/probe.py`: validation checklist (FR-INP-03): exists, readable, parses, has video, duration known, quick integrity (frames/duration present); rejections for audio-only, directories, missing files with RULE-19 messages; `--json` output
- tests: `tests/unit/test_metadata.py` (9 tests against recorded ffprobe JSON), `tests/integration/test_probe.py` (6 tests with lavfi-generated fixtures covering success, audio-only rejection, leading-dash/space filenames, nonexistent, directory, --json)

evidence: pytest 32 passed; mypy strict 0 issues in 42 files; ruff clean; `clipforge probe` on real 1080p30 fixture prints full metadata + compatibility; audio-only refused with "no video stream" message; leading-dash and spaced filenames work; truncated fixture caught by quick integrity check (no frames/duration).

next: Phase 3 (Plan and dry-run). The bpp feasibility line in compatibility report is deferred to Phase 3's `planner/feasibility.py`.

### 2026-11-14 · Phase 1 review and fixes

what: dispatched a senior-reviewer subagent over the whole Phase 1 tree; it confirmed all build items, all rules, and all done-when conditions, and found no Critical defects. Five Important findings, four fixed in code and one (the commit) pending owner word:
- demuxer count was off by one (the `D..` legend line counted as a row): regex tightened to `\s*D\s`, fake runner regenerated from real `ffmpeg -demuxers` output, doctor now reports 377 and matches reality
- empty or comment-only `config.yaml` was rejected; now yields defaults (users create such files ahead of configuring)
- XDG environment variables were ignored for config, database, and logs: new `utils/paths.py` resolvers (`config_home`, `data_home`, `state_home`), wired into `core/config.py`, honored by `default_config_path()` and `PathsConfig` defaults
- pyproject license moved from `GPL-3.0-or-later` to `GPL-3.0-only` to match LICENSE and the docs; the precise only-or-later choice is flagged to the owner
- stale doc claims fixed: PRD and ARCHITECTURE build-status lines now say Phase 1 of 15 done; ARCHITECTURE tree label for `cli/__init__.py` corrected

evidence: pytest 19 passed (3 new tests: empty YAML, XDG override, relative XDG ignored); mypy strict 0 issues in 37 files; ruff clean; doctor reports 377 demuxers, equal to the real count from `ffmpeg -demuxers`.

next: deferred minors from the review, listed in the gotchas entry below. The commit itself (review Important 5) is held at the owner's request: review only, no commit, no push.

### 2026-11-14 · Phase 1, Foundation

what: built the installable package skeleton per the Phase 1 build table:
- `pyproject.toml`: PEP 621 packaging, console script `clipforge`, ruff, mypy (strict), and pytest config; editable install with `pip install -e ".[dev]"` on Python 3.14
- `src/clipforge/**`: all 11 module directories with `__init__.py` and a `py.typed` marker; `core/constants.py` (states, caps 4/3/8, 4 MiB, 5% margin, target 3,984,589 bytes, exit codes, 2/5/10 s delays), `core/errors.py` (full 8-class hierarchy), `core/config.py` (every blueprint section 18 key, YAML load, CLI-over-file-over-defaults)
- CLI: Typer app with all 16 commands registered (FR-CLI-01 order); `doctor` and `info` are real; 14 stubs print the delivering phase and exit 2
- `doctor` runs against the real stack (RULE-05 argument lists from the first call): ffmpeg 9.0.2, ffprobe, libvpx-vp9, libopus, vaapi all present; libvmaf honestly reported optional and absent in this build; 377 demuxers; all 8 common container families readable
- tests: `tests/unit/test_config.py` (11 tests, precedence and key-naming errors) and `tests/unit/test_doctor.py` (5 tests, mocked runner)

evidence: `pytest` 16 passed; `mypy --strict` 0 issues in 36 files; `ruff check` and `ruff format --check` clean; `clipforge --help` lists 16 commands; `clipforge doctor` exit 0; stubs exit 2 with the RULE-19 message shape.

next: Phase 2 (Probe). The doctor error path (exit 3 on missing required components) is wired but untested on a real broken machine; the mocked test covers it.

### 2026-11-13 · project documents

what: created the full documentation suite in the repo root:
- `PRD.md`: requirements with FR/NFR IDs, personas, workflows, data model, success metrics
- `ARCHITECTURE.md`: runtime model, 11-module reference with file-level layout, sequence diagrams, storage design, tech stack, design decisions
- `Rules.md`: 75 binding rules in two halves (what we do / what we avoid), library whitelist and blocklist, error handling law, AI boundaries, escalation list, pre-merge checklist
- `Phases.md`: blueprint milestones M0-M9 expanded into 15 balanced phases with build tables, done-when lists, and a progress log
- `Design.md`: CLI design system: color tokens with hex and 256 values, four themes, font requirements, typography hierarchy, layout zones, symbols, motion, microcopy voice with examples

evidence: every file passed the no-slop scanners (`banned_phrase_scan.py` and `structure_scan.py` from the unslop skill) with zero violations and zero em-dashes per 1k. Git status shows all six as untracked or modified pending the next commit.

next: implementation starts at Phase 1. Nothing in code exists yet.

### 2026-11-12 · repository created

what: repository initialized as `Personal_ClipForge` with remote `Aak4shz/Personal_ClipForge` on GitHub. Initial commit `8d3dcb1` added the GNU GPL v3 `LICENSE` and an empty `README.md`.

evidence: `git log` shows one commit; `LICENSE` is the standard GPL-3.0 text.

next: documentation (done 2026-11-13), then Phase 1.

## 4. Phase tracker

The done-when criteria for each phase live in Phases.md; this table is the state mirror. Statuses: `not started`, `in progress`, `done (date)`.

| Phase | Name | Status | Date |
|---|---|---|---|
| 1 | Foundation | done (2026-11-14) | 2026-11-14 |
| 2 | Probe | done (2026-11-18) | 2026-11-18 |
| 3 | Plan and dry-run | done (2026-11-19) | 2026-11-19 |
| 4 | Encode engine | done (2026-11-20) | 2026-11-20 |
| 5 | MVP full run | done (2026-11-20) | 2026-11-20 |
| 6 | Smart size control | done (2026-11-22) | 2026-11-22 |
| 7 | Quality gates and ladder | done (2026-11-25) | 2026-11-25 |
| 8 | Persistence | done (2026-11-25) | 2026-11-25 |
| 9 | Resume and recovery | done (2026-11-26) | 2026-11-26 |
| 10 | Fault tolerance | done (2026-11-28) | 2026-11-28 |
| 11 | Recovery commands | done (2026-11-28) | 2026-11-28 |
| 12 | Batch, queue, dashboard | done (2026-11-29) | 2026-11-29 |
| 13 | Performance and diagnostics | done (2026-11-30) | 2026-11-30 |
| 14 | Hardening | done (2026-12-02) | 2026-12-02 |
| 15 | Packaging | done (2026-12-02) | 2026-12-02 |

Blueprint milestone mapping (for cross-reference with the PRD): M0 is Phase 1; M1 is Phases 2 and 3; M2 is Phases 4 and 5; M3 is Phases 6 and 7; M4 is Phases 8 and 9; M5 is Phases 10 and 11; M6 is Phase 12; M7 is Phase 13; M8 is Phase 14; M9 is Phase 15.

## 5. Currently working on

*Filled in by whoever claims work. Cleared when the claim finishes or is abandoned (say which in the log).*

| Field | Value |
|---|---|
| Claimed by | (none) |
| Phase | v1.0.0 shipped |
| Files in flight | none |
| In-flight detail | Tag published and Arch package build verified. |
| Claimed at | — |

## 6. Decisions log

Owner decisions that shaped the project, newest first. The open decisions D1 to D13 live in PRD.md section 14; they land here as they get made.

| Date | Decision | Choice | Where it lands |
|---|---|---|---|
| 2026-11-14 | D13, SPDX precision | GPL-3.0-only | `pyproject.toml` license field; LICENSE and docs already read as plain GPL-3.0 |
| 2026-11-12 | D13, license half | GPL-3.0 | `LICENSE` committed; noted in README and ARCHITECTURE.md |
| 2026-11-13 | D13, naming half | Product name stays ClipForge; repo stays `Personal_ClipForge` | README title; this file's header |

Still open: D1 through D12 (PRD.md section 14). None block Phase 2. D1 (which platform drives the 4 MiB limit) is worth settling before Phase 5 tunes defaults, because it may move the margin and profile defaults.

Commit status: the owner has held off committing Phase 1 for now ("only review"); git history still shows only the initial commit. The Phase 1 work and its doc updates stay uncommitted in the working tree until the owner says otherwise.

## 7. Gotchas and lessons

Append-only. One entry per lesson, written for the session that has not lived it.

| Date | Lesson |
|---|---|
| 2026-11-13 | Project prose has a hard no-slop standard. The unslop skill's scanners (`banned_phrase_scan.py`, `structure_scan.py`) are the objective check; run them on any new or edited project document. Zero em-dashes is the recurring trap: they hide inside diagram labels and table cells, not just prose |
| 2026-11-13 | Owner preference, learned across sessions: documents in humanized English, no emojis anywhere in project files, direct tone. Chat with the owner is Hinglish; project files are English |
| 2026-11-13 | The docs deliberately split heavy blueprint milestones into two phases (M2 into Phases 4 and 5, and so on). Do not merge them back; the balance is the point |
| 2026-11-13 | Budget math must land in Phase 3, not Phase 6, because the dry-run feasibility estimate needs it. `optimizer/budget.py` is built early and reused later. Phases.md Phase 3 build table says this explicitly |
| 2026-11-14 | `modern-web-guidance` skill (Google Chrome team) installed at `.agents/skills/`, with `skills-lock.json` at repo root. It triggers only for HTML/CSS/client-side JS work, so it stays quiet during the Python CLI phases. It is untracked in git; commit it (keeps the skill pinned for any machine or agent) or gitignore it before the first commit. Telemetry opt-out: `DISABLE_TELEMETRY=1` |
| 2026-11-14 | Pydantic v2 does not validate field defaults unless `validate_default=True` is set on the model config. The paths expansion validator silently never ran on defaults until a test caught it. All config sections now set it, so a bad built-in default fails loudly. Relevant again the next time a config validator is added |
| 2026-11-14 | This machine's ffmpeg 9.0.2 build has no libvmaf filter, so `clipforge doctor` reports it as optional and absent. When Phase 7 needs the vmaf gate, the Arch `ffmpeg` package may need checking for a vmaf-enabled alternative, or `metric: ssim` stays the default. Doctor already tells the truth about this |
| 2026-11-14 | Deferred review minors, each with its landing point: stub phase numbers for `status`/`report`/`config`/`clean` are not in any Phases.md build table (plan gap; owner assigns, 8 and 11 look right); escaped per-clip exceptions' exit codes are provisional and revisit in Phase 5; doctor could distinguish "absent" from "ran and failed" in details; doctor's exit-3 path and non-zero-runner path need one test each; CLI-level tests (stub exits 2, error codes, Ctrl+C 130) worth adding in Phase 2; `retry_delays_seconds` accepts an empty list, add `min_length=1` in Phase 10; test names should carry FR IDs as they grow; Phase 7 needs a `psnr_min` key or a special case; Phase 3's budget math must compute the target from the effective config (`max_size` x margin), not from `TARGET_CLIP_SIZE_BYTES`; FR-SPL-01's 1..600 s duration bound is unenforced and belongs in Phase 3; version lives in pyproject and `__init__.py`, dedupe or sync in Phase 15 |

## 8. Environment and quick facts

| Fact | Value |
|---|---|
| Platform | Arch Linux (primary and only supported target for v1.0) |
| Target hardware | Intel i3-1215U, 8 GB RAM, Intel UHD graphics |
| Runtime | Python 3.11+ (planned) |
| Media engine | FFmpeg and FFprobe, system packages, features verified by `clipforge doctor` |
| Core libraries (whitelist) | Typer, pydantic, PyYAML, Rich, psutil, sqlite3 stdlib; full list in Rules.md section 1.2 |
| Non-negotiable caps | 4 MiB hard limit per clip, 5% internal margin, 4 size attempts, 3 fault retries, 8 total encodes per clip; details in Rules.md RULE-15 and PRD FR-OPT |
| Priority order | reliability, then size, then quality, then performance (RULE-53 protects it) |
| Test policy | Fixtures generated by script, never committed; acceptance criteria in PRD section 12 |

## 9. Document inventory

| File | Purpose | Status | Last touched |
|---|---|---|---|
| `README.md` | Public face: what the tool is, planned interface, honest status badge | complete | 2026-11-12 |
| `PRD.md` | Requirements: FR/NFR IDs, personas, workflows, ER model, metrics, open decisions | complete | 2026-11-12 |
| `ARCHITECTURE.md` | How it is built: modules, files, flows, storage, stack, design decisions | complete | 2026-11-12 |
| `Rules.md` | Conduct: whitelist, blocklist, error handling, AI boundaries, checklist | complete | 2026-11-13 |
| `Phases.md` | Build schedule: 15 phases, build tables, done-when, session discipline | complete | 2026-11-13 |
| `Design.md` | Presentation: colors, themes, fonts, typography, layout, symbols, voice | complete | 2026-11-13 |
| `Memory.md` | This file: cross-session state | living | 2026-11-14 |
| `LICENSE` | GPL-3.0 | complete | 2026-11-12 |
| `pyproject.toml` | Packaging and tool config: deps, console script, ruff, mypy, pytest | complete | 2026-11-14 |
| `src/clipforge/**` | All source code: probe, planner, encoding, optimizer, scheduler, storage, recovery commands, batch/queue/dashboard, benchmark, reporting, logging | Phases 1-15 done | 2026-12-02 |
| `tests/**` | Test suite: unit and integration tests per phase (290 passing) | Phases 1-15 done | 2026-12-02 |
| `PKGBUILD` | Arch Linux package recipe (system FFmpeg, man page, license, completions) | complete | 2026-12-02 |
| `docs/clipforge.1` | Man page covering all 16 commands, flags, exit codes, and files | complete | 2026-12-02 |
| `CHANGELOG.md` | Release changelog assembled from phases 1-15 | complete | 2026-12-02 |
| `docs/superpowers/specs/` | Design docs, one per phase where the choices were not obvious | living | 2026-11-29 |
| `docs/superpowers/plans/` | Implementation plans, task-by-task with tests | living | 2026-11-29 |
| `.venv/` | Local virtualenv, Python 3.14, editable install (gitignored) | active | 2026-11-14 |

## 10. Open questions

| Question | Blocks | Owner action |
|---|---|---|
| D1: which platform or use drives the 4 MiB limit? | Phase 5 default tuning (margin, profile) | Decide before or during Phase 5 |
| D2 to D12 (PRD section 14) | Mostly defaults; none block Phases 1 to 4 | Settle as the relevant phase arrives |

---

*This file works only if it stays true. If you find it stale, fix it before trusting anything else in the repo. If you finish work and do not update it, the next session inherits a lie; that is the one failure this document cannot recover from on its own.*
