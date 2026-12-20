# Changelog

All notable changes to ClipForge live here.

## [2.1.0]

- `psclip` opens the terminal workspace for choosing files, previewing splits, running batches, and reopening saved jobs. The workspace is included in the standard install.
- The workspace replaces the public subcommands from v2.0.0. Open **Jobs** to resume, retry, verify, or view a report.
- The release dependency audit and SBOM cover the workspace and its runtime dependencies.

## [2.0.0] - 2026-12-16

- New builds install Personal ClipForge as the `personal-clipforge` package and expose the `psclip` command, man page, and shell completions.
- Existing job databases, logs, and configuration are available at their existing XDG paths. Update scripts and completion setup to call `psclip`.
- Cleanup previews job-owned files before deletion. Resume checks published clip hashes, and batch jobs report rejected inputs in their exit status.
- Report exports support redaction. Report and manifest readers validate their schemas and sizes. Planning caps jobs at 20,000 clips, and each encode has a wall-clock deadline.
- Release assets include checksums, build attestations, and a Python dependency SBOM.

## [1.0.0] - 2026-12-02

v1.0.0 ships all 15 build phases (milestones M0 through M9). No stubs remain.

### Packaging and CLI
- Version metadata reads `clipforge.__version__` (`1.0.0`) dynamically in `pyproject.toml`.
- Arch Linux `PKGBUILD` wires system `ffmpeg`, installs `/usr/bin/clipforge`, places the `clipforge(1)` man page and `GPL-3.0-only` license on disk, and ships bash and zsh completions.
- `docs/clipforge.1` covers all 16 commands, flags, exit codes, and XDG directories.
- Typer shell completion works for bash and zsh.

### Splitting, Encoding, and Smart Balance
- `clipforge probe` checks streams via FFprobe and prints compatibility verdicts (`--deep-scan`, `--json`).
- Microsecond `[start, end)` boundary math handles `merge_into_previous`, `keep`, and `drop` tail policies, enforcing the 4 MiB ceiling with a 5% margin (`split --dry-run`).
- WebM encoding (`libvpx-vp9` + `libopus`) provides `fast`, `balanced`, and `best` profiles, watchdog stall detection, SIGTERM-to-SIGKILL escalation, and atomic `.part` publishing.
- Smart Balance starts from CQ CRF and drops bitrate by at least 3% on oversize retries. Two-pass fallback kicks in next, bounded by the hard caps (4 size attempts, 3 fault retries, 8 total encodes).
- Quality gates check FFprobe validity, SSIM/PSNR sampling, and optional VMAF with SSIM fallback, paired with `--on-oversize` degradation (`fail`, `fps`, `downscale`, `both`).

### Persistence, Recovery, Batch, and Diagnostics
- SQLite WAL storage (schema v2) and atomic `manifest.json` commits happen ahead of filesystem writes, guarded by `JobLock`, SHA-256 input fingerprints, and disk space checks.
- Four-class failure classification drives `2/5/10 s` fault retries and skips corrupt clips.
- Recovery commands cover `resume`, `retry`, `reprocess`, `verify` (`--deep`, `--rebuild`), `cancel`, `status`, `report`, `config`, and `clean`.
- `batch` splits folders recursively, `queue` manages priority, and the Rich `Live` dashboard enforces exact counter invariants alongside `--json-progress` and `--no-dashboard`.
- Resource guards throttle threads under RAM pressure, pause on `/sys/class/thermal` spikes, support optional VAAPI (`--hw-accel`), and drive `benchmark` and `doctor`.
- `scripts/make_fixtures.sh` and `SM-1` through `SM-7` tests cover the media matrix, rotating logs, and 2 KiB stderr tails.
