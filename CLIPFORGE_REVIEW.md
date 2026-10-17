# ClipForge repository review

**What this repo does:** ClipForge probes local video files, encodes them into size-capped WebM clips, and records progress in SQLite, a manifest, and a report. It is designed for one Linux user running jobs with hundreds of clips. A second terminal may inspect, pause, or resume a job, so the review treats those operations as normal use.

Reviewed commit `400c09d`. Scope included the CLI, planning, probing, encoding, quality checks, scheduler, persistence and recovery, monitoring, reports, and installation files. Findings are ordered by impact within each group. See [remediation in the working tree](#remediation-in-the-working-tree) for the changes made after this review.

## Must fix

1. **A new job can overwrite another video's clips.** [Batch allocation](src/clipforge/cli/commands/batch.py#L53), [split duplicate check](src/clipforge/cli/commands/split.py#L509), [publication](src/clipforge/utils/atomic.py#L30).
   - **What this is:** Each output folder holds numbered clips and one set of job metadata.
   - **Problem:** Batch folder allocation only tracks names used in the current batch. Two separate batches with different videos named `holiday.mp4` can select the same output folder. The duplicate check looks up the input and folder together, so a different input passes and publication replaces existing clips.
   - **Fix:** Under the output lock, reject destinations already owned by another job or containing existing ClipForge artifacts. Let batch pick another available folder.
   - **If we skip it:** A later run can replace completed clips, mix in leftovers, and leave old database rows pointing at a different video's output.

2. **Output operations can follow symbolic links outside the output folder.** [Cleanup](src/clipforge/cli/commands/clean.py#L18), [scheduler](src/clipforge/manager/scheduler.py#L180), [temporary manifest](src/clipforge/storage/manifest.py#L55), [temporary report](src/clipforge/reporting/report.py#L107).
   - **What this is:** Encoding, cleanup, and metadata writers create or remove files in the chosen output directory.
   - **Problem:** An existing linked temporary directory is treated as a valid directory. The scheduler checks clip parts against that temporary directory itself, cleanup enumerates it, and the two JSON writers open predictable temporary filenames while following links. This violates output containment in directories the user did not create or fully control.
   - **Fix:** Reject linked internal directories, confine cleanup to verified directory entries, and use securely created same-directory temporary files for JSON. Check all output mutations against the output root.
   - **If we skip it:** Someone who controls a shared output directory can put writable files outside it at risk of modification or deletion.

3. **Generated recovery commands do not safely quote filenames for a shell.** [Report command builder](src/clipforge/reporting/report.py#L14).
   - **What this is:** `report.json` tells the user which command to run after a partial job.
   - **Problem:** Wrapping paths in double quotes leaves shell expansion and quote handling active. A legitimate filename containing a double quote can break the command. Shell syntax in a filename can be interpreted if the user pastes the command into a shell.
   - **Fix:** Build the command from an argument list and format it using `shlex.join` for the Linux shell.
   - **If we skip it:** Copying a recovery command can target the wrong path or run unintended shell actions.

4. **Media subprocesses lack an explicit offline boundary.** [Input acceptance](src/clipforge/cli/inputs.py#L49), [probe arguments](src/clipforge/probe/ffprobe.py#L38), [encode arguments](src/clipforge/encoding/builder.py#L107), [quality inputs](src/clipforge/optimizer/quality.py#L134).
   - **What this is:** ClipForge promises offline processing, including when it opens local media.
   - **Problem:** Explicit input paths can point to local playlist or manifest formats. Checking the outer path and passing arguments without a shell does not control how FFmpeg opens resources referenced by that file. The media subprocesses have no explicit local-only protocol policy.
   - **Fix:** Apply a local-only protocol policy to every media input and reject playlist or manifest formats that depend on external resources. Cover probing, encoding, quality checks, and deep scans.
   - **If we skip it:** The offline guarantee depends on the installed FFmpeg build and the type of media opened. This is a source-level finding.

5. **Resume, retry, and reprocess can change a job before acquiring its lock.** [Resume](src/clipforge/cli/commands/resume.py#L110), [queue resume](src/clipforge/cli/commands/queue.py#L215), [retry](src/clipforge/cli/commands/retry.py#L167), [reprocess](src/clipforge/cli/commands/reprocess.py#L216), [scheduler lock](src/clipforge/manager/scheduler.py#L185).
   - **What this is:** The output lock is intended to prevent two processes from changing the same job at once.
   - **Problem:** A job marked paused may still be finishing its active clip. Resuming from a second terminal can change the state to `PROCESSING` and reset in-flight rows before `run_job` detects the lock and rejects the second command. The first process can then miss the pause.
   - **Fix:** Acquire the lock before any recovery writes. Re-read job and clip state under the lock, then keep it through the run. Use guarded state updates for pause and cancel.
   - **If we skip it:** A command that reports a lock conflict can still change the job or undo a pending pause.

6. **Database rebuild requires a working database and can report missing clips as completed.** [Rebuild entry](src/clipforge/cli/commands/verify.py#L94), [reconciliation](src/clipforge/cli/commands/verify.py#L260), [counter update](src/clipforge/cli/commands/verify.py#L299).
   - **What this is:** `verify --rebuild` is advertised as recovery from a damaged database using the manifest and output files.
   - **Problem:** The command opens the database and requires an existing job row before entering rebuild. During reconciliation, it sets a missing completed clip to `FAILED` but computes totals from its old manifest state. A temporary database check produced a job marked `COMPLETED` with one completed clip in the counters and a `FAILED` clip row.
   - **Fix:** Add a manifest-first recovery path that can create a replacement database after validating the manifest and checking on-disk output. Rebuild transactionally, preserve available timing and metadata, and calculate counts from reconciled rows.
   - **If we skip it:** Losing the database can make a job unrecoverable through the advertised command, and a partial repair can overstate how much work survived.

7. **The recommended retry command can exit successfully without retrying a failed clip.** [Retry state gate and selection](src/clipforge/cli/commands/retry.py#L141), [failure states](src/clipforge/manager/scheduler.py#L133), [report recommendation](src/clipforge/reporting/report.py#L24).
   - **What this is:** The report points users to `retry --failed` or `retry --needs-review` after problems.
   - **Problem:** `retry` exits early for `COMPLETED_WITH_ISSUES`, which is the common state when some clips succeed and others fail. It also selects only `FAILED` for `--failed`, even though the scheduler counts `FAILED_SIZE` and `FAILED_LIMIT` as failures.
   - **Fix:** Allow selection on `COMPLETED_WITH_ISSUES` and make `--failed` use the same failure states as the scheduler. Add a CLI test that starts with one completed clip and one failed clip.
   - **If we skip it:** The command reports success to people and scripts while leaving the intended clips untouched.

8. **Batch and resume can disagree about the same video's clip boundaries.** [Batch planning](src/clipforge/cli/commands/batch.py#L199), [snapshot](src/clipforge/manager/scheduler.py#L220), [resume planning](src/clipforge/manager/recovery.py#L91).
   - **What this is:** The stored settings should let resume reconstruct the original clip indexes and time ranges.
   - **Problem:** Batch plans with default tail behavior and then saves the configured policy. A 2.5-second video with a 2-second target and `tail_policy: keep` yields one 2.5-second batch boundary. Reconstructing from the config yields boundaries of 2 and 0.5 seconds. The scheduler skips completed indexes without checking whether their time ranges still match.
   - **Fix:** Create the effective config before planning and use the same planning inputs for split, batch, and resume. Verify saved timing against recovered boundaries for existing jobs.
   - **If we skip it:** Resuming a batch can add overlapping output or change which portion of the video a clip index represents.

9. **The configured maximum can defeat the advertised 4 MiB cap.** [Config validation](src/clipforge/core/config.py#L91), [CLI override](src/clipforge/cli/commands/split.py#L457), [scheduler size check](src/clipforge/manager/scheduler.py#L749).
   - **What this is:** ClipForge advertises 4,194,304 bytes as the absolute maximum for each released clip.
   - **Problem:** The config accepts an 8 MiB maximum and the scheduler uses it for final acceptance. For a lower custom limit, initial bitrate and retry math still target the default budget, so retries can aim above the requested cap.
   - **Fix:** Enforce 4 MiB as the upper bound and derive the encoding target from the effective lower limit. Test both above-limit configuration and a smaller working cap.
   - **If we skip it:** A job can accept files too large for a 4 MiB upload limit or waste retries when the user requests smaller clips.

10. **Deep verification can pass without checking clip content.** [Verify comparison](src/clipforge/cli/commands/verify.py#L171), [resume deep check](src/clipforge/cli/commands/resume.py#L205), [manifest hashes](src/clipforge/manager/scheduler.py#L282).
    - **What this is:** Both deep options are documented as full decode checks, and the manifest records file hashes.
    - **Problem:** `verify --deep` reads container and stream headers through `verify_clip`. `resume --deep-verify` checks file sizes only and returns immediately if the manifest is missing. The comparison also leaves missing manifest rows unflagged. A same-size clip with a damaged payload can pass when its headers are still readable.
    - **Fix:** Share a bounded full-decode check, compare stored hashes when available, and report missing records explicitly when claiming manifest agreement.
    - **If we skip it:** Users can receive an integrity success message for damaged output.

11. **Resume can reject a job even when there is enough space to finish it.** [Scheduler preflight](src/clipforge/manager/scheduler.py#L217), [space estimate](src/clipforge/monitoring/sampler.py#L47).
    - **What this is:** The disk preflight reserves space before the scheduler decides which clips need work.
    - **Problem:** A 100-clip job with 90 finished clips still requires enough free space for all 100 clips plus margin. With 100 MiB free and 10 clips remaining at the default cap, the estimate for remaining output is 52 MiB, but preflight asks for 430 MiB.
    - **Fix:** Load the existing job and reconcile its clip states before estimating the remaining writes and temporary workspace.
    - **If we skip it:** A disk-full recovery can demand hundreds of unneeded MiB or force users to move a mostly finished job.

12. **The same job becomes invisible when paths are spelled differently.** [Stored paths](src/clipforge/storage/repo.py#L24), [lookup](src/clipforge/storage/repo.py#L346), [queue resume](src/clipforge/cli/commands/queue.py#L195).
    - **What this is:** CLI commands identify a job by its input and output paths.
    - **Problem:** SQLite compares the two strings exactly. A temporary database confirmed that a job inserted with relative paths could not be found using absolute paths to the same files. Queue resume also interprets stored relative paths from the current directory.
    - **Fix:** Store and look up canonical absolute paths. Provide a migration or explicit lookup fallback for existing records, with collision handling.
    - **If we skip it:** Resume and status can fail for an existing job, and alternate paths can bypass the duplicate check.

13. **A crash between publication and the database update can cause a finished clip to be encoded again.** [Scheduler publication](src/clipforge/manager/scheduler.py#L844), [terminal update](src/clipforge/manager/scheduler.py#L912), [recovery](src/clipforge/manager/recovery.py#L124).
    - **What this is:** The recovery design promises to leave already finished clips alone.
    - **Problem:** The scheduler publishes the final file before recording the terminal clip state. A stop in that window leaves a final file with a nonterminal database row. Resume skips only terminal rows, so it can encode the clip again and replace the file.
    - **Fix:** Record enough verified publication state to reconcile the final file after a crash. Add a test that stops the run immediately after the rename and asserts zero repeat encodes.
    - **If we skip it:** An interrupted run can redo expensive work or replace output that was already verified.

14. **Clip validation accepts the wrong container and can publish mixed validation failures.** [Container and timing checks](src/clipforge/encoding/verify.py#L90), [timing retry branch](src/clipforge/manager/scheduler.py#L828).
    - **What this is:** The last checks before publication should enforce the container, codecs, dimensions, and timing.
    - **Problem:** The installed FFprobe reported `matroska,webm` for a plain Matroska file with VP9, and ClipForge accepted it. Missing duration or dimensions can also bypass expected-value checks. If a clip has a timing fault and a separate container or codec fault, exhausted timing retries can still publish it as `NEEDS_REVIEW`.
    - **Fix:** Check the actual EBML document type, require metadata when an expected value was supplied, and allow the review-publish route only for a timing-only fault.
    - **If we skip it:** A file can be published as WebM even when it fails the stated format or verification rules.

## Should fix

15. **Probe and quality subprocesses can stall the entire job.** [Probe subprocess](src/clipforge/probe/ffprobe.py#L70), [quality runner](src/clipforge/optimizer/quality.py#L32), [deep scan](src/clipforge/cli/commands/probe.py#L251).
    - **What this is:** The encode runner has a progress watchdog. The other media subprocesses run synchronously.
    - **Problem:** A probe stuck on a slow read, or a quality filter that stops making progress, has no deadline. A quality stall happens while the scheduler holds the output lock.
    - **Fix:** Add bounded waits and typed errors to normal probe and quality calls. Give whole-file deep scans cancellation or a suitable progress-based deadline.
    - **If we skip it:** One stuck subprocess can stop a batch from moving to its next video.

16. **A perfect PSNR result is treated as failure.** [PSNR parser](src/clipforge/optimizer/quality.py#L69), [measurement](src/clipforge/optimizer/quality.py#L160).
    - **What this is:** PSNR is an optional quality metric. Identical frames have an infinite PSNR score.
    - **Problem:** The parser accepts only digits and dots. Comparing a tiny static clip to itself returned “failed to parse psnr score” on the installed FFmpeg.
    - **Fix:** Accept positive infinity as a successful comparison and represent that result explicitly in reports so JSON stays valid.
    - **If we skip it:** Identical frames can trigger unnecessary retries or get marked for manual review.

17. **Verification and manifest processing do repeated work on long jobs.** [Verify lookup](src/clipforge/cli/commands/verify.py#L171), [manifest updates](src/clipforge/manager/scheduler.py#L954).
    - **What this is:** Each completed clip refreshes the manifest, and verify finds the matching manifest record for each clip.
    - **Problem:** Verify creates and scans the manifest list for every clip. The scheduler serializes and syncs an ever-growing manifest after every clip. A 720-clip job writes 259,560 clip records across its per-clip checkpoints, plus its final write.
    - **Fix:** Index manifest rows once. Preserve per-clip database durability and keep the manifest checkpoint policy explicit if replacing full rewrites with incremental updates.
    - **If we skip it:** Metadata overhead grows roughly with the square of the clip count. Encoding-time impact was not benchmarked.

18. **The Arch build skips source-archive integrity verification.** [PKGBUILD source and checksum](PKGBUILD#L28).
    - **What this is:** The documented Arch build downloads a versioned archive and packages it locally.
    - **Problem:** `sha256sums=('SKIP')` leaves that archive unverified. Bash syntax checks pass, but they cannot detect a changed archive.
    - **Fix:** Pin the release archive checksum and verify the installed package from a clean Arch build.
    - **If we skip it:** A changed release archive can produce a different package without an integrity error.

19. **The configured strict type check fails on the tests.** [Fingerprint test](tests/unit/test_leftovers.py#L115), [report test](tests/unit/test_leftovers.py#L356), [integration runner double](tests/integration/test_hardening_matrix.py#L393).
    - **What this is:** The repository configures strict mypy checks for both source and tests.
    - **Problem:** The full command reported 10 errors in two test files. These include broad mapping types, indexing un-narrowed objects, and two test doubles returning `Any`. A source-only run passed.
    - **Fix:** Type the test fixtures and wrapped runner accurately, and narrow object values before indexing.
    - **If we skip it:** Contributors cannot use the configured full type check as a clean regression signal.

20. **The documented batch example uses a flag that batch does not accept.** [README example](README.md#L478), [batch options](src/clipforge/cli/commands/batch.py#L75).
    - **What this is:** The README shows a recursive batch with `--max-size 4MiB`.
    - **Problem:** That flag is registered for split only. Copying the batch example fails during argument parsing, before any video is opened.
    - **Fix:** Remove the redundant flag from the batch example and document the config setting for a lower batch cap.
    - **If we skip it:** The published batch example fails when copied as written.

## Verification

- `.venv/bin/pytest -ra` passed all 290 tests.
- `.venv/bin/ruff check src tests` and the source-only mypy check passed. Full mypy reported 10 errors in two test files.
- Bash parsed both `PKGBUILD` and `scripts/make_fixtures.sh` successfully.
- Isolated checks covered retry, rebuild counters, path identity, batch and resume boundaries, maximum-size validation, Matroska verification, and the PSNR edge case. Security findings are from source inspection.

**Verdict:** Fix findings 1–14 before relying on unattended batches or recovery. Start with output ownership, output containment, and recovery locking.

**Not checked:** Live dependency advisories, clean Arch package installation, GPU acceleration on physical hardware, and long-run resource benchmarks.

## Remediation in the working tree

| Finding | Change |
|---|---|
| 1. Output ownership | Split checks existing jobs and artifacts while holding the output lock. Batch assigns a new folder when another video already owns the name. |
| 2. Output containment | The scheduler rejects linked work directories, clean skips them, and metadata writes use unique temporary files. The output lock requires a regular file. |
| 3. Recovery command quoting | Recovery commands use shell-quoted argument lists with absolute paths. |
| 4. Offline operation | Probe, encode, and quality tools use a local file protocol and an allowlist of standalone formats. The same restrictions apply to deep scans and clip verification. |
| 5. Recovery locking | Recovery holds the output lock while reading and changing state. Queue pause and cancel check the previous state before writing. Retry and reprocess requeue their selected clips in one database transaction. |
| 6. Database rebuild | Rebuild starts from the manifest and checks the files before replacing a missing or damaged database. It backs up damaged SQLite files and preserves unrelated jobs when repairing a healthy database. Counts come from the reconciled rows, and saved timings are carried forward. |
| 7. Retry selection | Jobs completed with issues can be retried. `--failed` includes size and retry-limit failures. |
| 8. Plan consistency | Batch and resume use the configured duration, tail policy, audio channels, and size target. Recovery refuses a plan that disagrees with saved timings or the saved clip count. |
| 9. Size cap | Configuration enforces 4 MiB as the ceiling. Planning and retries derive their budgets from the user's lower cap and safety margin. |
| 10. Deep verification | Deep checks decode video and audio with a deadline. Verification reports missing records and checks recorded sizes and SHA-256 hashes. |
| 11. Resume disk estimate | Preflight budgets for the clips still to be written. A job with no clips left to write skips the preflight. |
| 12. Path identity | New jobs store canonical paths. Lookup resolves legacy relative paths against the current directory and refuses conflicting owners. |
| 13. Crash-safe publication | SQLite records the verified SHA-256 and terminal clip state before the final rename. Resume can finish publishing a staged clip and skips encoding one already published. |
| 14. WebM validation | Verification reads the EBML document type and requires expected duration and dimensions. Only an isolated timing mismatch can be published for review. |
| 15. Subprocess deadlines | Header probes have a 60-second limit, quality and clip decode checks have five-minute limits, and the whole-input scan has a one-hour limit. |
| 16. Perfect PSNR | An infinite score passes the quality gate and appears as the string `"inf"` in JSON. |
| 17. Manifest work | Verification indexes records once. The scheduler prepares each record once per run and persists hashes and running counters. The required atomic `manifest.json` update after every clip still rewrites the full snapshot, so total manifest bytes written remain quadratic in the number of clips. |
| 18. Arch archive | The requested release tag was unavailable. The recipe pins the checked-out source commit and verifies its SHA-256. `makepkg --verifysource` passed, the package built with build dependencies staged in a temporary directory, and the extracted command reported its version and showed batch help. |
| 19. Typing | The test fixtures and encoder doubles now pass strict mypy alongside the source. |
| 20. Batch example | The README uses the supported batch options and explains how to set a lower cap. |

A legacy database that stored relative paths needs the original working directory for those entries. Rebuild requires the original job metadata for legacy manifests that omit the input or timings. If a corrupt database has SQLite WAL sidecar files, rebuild asks the operator to preserve and move the database and its sidecars before creating a replacement.

The Arch recipe currently packages the published `400c09d` snapshot. A tagged release containing the working-tree fixes will need its own source checksum. The package was tested from a temporary extraction without installing onto the host.

After the fixes, all 301 tests passed. Ruff, strict mypy, and `git diff --check` passed. A separate FFmpeg integration check decoded the newly encoded WebM, including its Opus audio.
