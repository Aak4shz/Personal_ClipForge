<div align="center">

# Personal ClipForge

**Offline video splitter that cuts any local video into fixed-length WebM clips, each one capped at 4 MiB.**

![License](https://img.shields.io/badge/license-GPL--3.0-blue)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Platform](https://img.shields.io/badge/platform-Linux-lightgrey)
![Status](https://img.shields.io/badge/status-v2.0.0_stable-brightgreen)

</div>

> **[Stable release v2.0.0](https://github.com/Aak4shz/Personal_ClipForge/releases/tag/v2.0.0).** This checkout prepares v2.1.0, which adds `psclip tui`. See [CHANGELOG.md](CHANGELOG.md) and the [`psclip` man page](docs/psclip.1).

---

## Contents

- [What it does](#what-it-does)
- [Installation](#installation)
- [Why](#why)
- [Priority order](#priority-order)
- [A run in numbers](#a-run-in-numbers)
- [Architecture](#architecture)
- [Processing pipeline](#processing-pipeline)
- [The 4 MiB budget](#the-4-mib-budget)
- [Smart Balance: quality under a size cap](#smart-balance-quality-under-a-size-cap)
- [Fault tolerance](#fault-tolerance)
- [Pause, resume, recovery](#pause-resume-recovery)
- [State machines](#state-machines)
- [What lands on disk](#what-lands-on-disk)
- [CLI](#cli)
- [Terminal dashboard](#terminal-dashboard)
- [Configuration](#configuration)
- [Output files](#output-files)
- [Privacy and safety](#privacy-and-safety)
- [Project layout](#project-layout)
- [Testing approach](#testing-approach)
- [Roadmap](#roadmap)
- [Honest limits](#honest-limits)
- [License](#license)

---

## What it does

You point it at a video file, or a folder of them. ClipForge probes each file, shows a compatibility report, cuts the timeline into frame-accurate 10-second segments, and encodes every segment on its own. Each finished clip is verified and published atomically. At the end you get the clips, a `manifest.json` with hashes and attempt history, and a `report.json` summary.

Nothing leaves the machine. No account, no upload, no telemetry. FFmpeg and FFprobe do the media work; Python holds the logic together.

```text
holiday_video/  (10 minutes in → 60 clips out)
├── clip_0001.webm    00:00 - 00:10
├── clip_0002.webm    00:10 - 00:20
├── ...
├── clip_0060.webm    09:50 - 10:00
├── manifest.json
└── report.json
```

All clips stay at or under 4 MiB. Batch mode puts each video's clips in its own folder so nothing mixes.

## Installation

Use your distribution's patched FFmpeg with FFprobe, the `libvpx-vp9` and `libopus` encoders, and the standard scale, trim, and audio resampling filters. FFmpeg 7.1.6 is the audited baseline. CI also exercises the FFmpeg shipped by Ubuntu 24.04 and current Arch. `libvmaf` and VAAPI are optional. Check the available encoders, filters, and timestamp-sync support with `psclip doctor`.

### pipx (any Linux with Python 3.11+)

```bash
pipx install 'git+https://github.com/Aak4shz/Personal_ClipForge.git@v2.0.0'
```

The `personal-clipforge` package exposes `psclip`. It uses the existing XDG locations for configuration, jobs, and logs. Update scripts and shell completions to use `psclip`.

To install from a local development checkout, run `pipx install .`. The [older `v1.0.0` source tag](https://github.com/Aak4shz/Personal_ClipForge/tree/v1.0.0) still installs the original `clipforge` command.

### Arch Linux (PKGBUILD)

The standalone `PKGBUILD` on `main` builds `personal-clipforge` from the checksum-verified `v2.0.0` source archive. Run these commands as your regular user from any directory.

```bash
sudo pacman -S --needed base-devel curl &&
    clipforge_build_dir=$(mktemp -d) &&
    cd "$clipforge_build_dir" &&
    curl --fail --show-error --location --output PKGBUILD \
        https://raw.githubusercontent.com/Aak4shz/Personal_ClipForge/main/PKGBUILD &&
    makepkg -si
```

To package a development build from the current committed checkout:

```bash
psclip_packages=$(mktemp -d)
bash scripts/build-arch-package.sh "$psclip_packages"
sudo pacman -U "$psclip_packages"/personal-clipforge-*-any.pkg.tar.zst
```

The Arch recipe declares a conflict with `clipforge` because earlier Arch builds of this project used that package name and installed the same Python module. The package includes the `psclip` man page and bash/zsh completions.

Rebuild after an Arch Python minor upgrade, such as 3.14 to 3.15. The package installs into the Python version's site-packages directory.

### Release assets

Pushing a version tag runs CI and prepares a draft GitHub release for review. The wheel, source distribution, and Arch package are built from the tagged commit. The standalone Arch recipe on `main` has its own pinned stable source and checksum.

Download the assets and `SHA256SUMS` from the same release. Check them with `sha256sum -c SHA256SUMS`. Use `gh attestation verify <asset> --repo Aak4shz/Personal_ClipForge` to check each asset's GitHub build provenance. Starting with v2.1.0, the Python runtime SBOM includes the optional TUI dependencies. Releases also record the Arch FFmpeg, VP9, and Opus package versions.

### Interactive terminal workspace (TUI)

Install the v2.1.0 wheel with the `tui` extra in a virtual environment. Run this from the directory containing the wheel.

```bash
python -m venv .venv
.venv/bin/python -m pip install './personal_clipforge-2.1.0-py3-none-any.whl[tui]'
.venv/bin/psclip tui
```

To install from this checkout, use `.[tui]` in place of the wheel filename.
The virtual environment has its own `psclip` and uses the usual XDG configuration and job database.
FFmpeg and FFprobe still come from your distribution.

- Drop a file into the focused **Video File** field, or use **Browse** (`Ctrl+O`).
  On KDE Konsole, select **Paste Location** if prompted. Terminals that don't forward
  file drops can use Browse instead. Plain, shell-escaped and local file URI paths work.
- **Preview split** shows the clip plan without encoding. **Start split** is the only
  control that starts a new single-video split. Multi-drop or **Add to batch** collects
  up to 100 local files. **Review batch** checks the selected list, not each video's encoding plan.
- Watch the active phase, attempt, clip progress, reported FFmpeg speed and ETA, and
  live output. One operation runs at a time; batch advances one video at a time.
- **Pause** finishes the active clip for a single split or resume. **Stop** (`Ctrl+X`)
  gives the job up to 10 seconds to stop cleanly before forcing it to exit.
  **Jobs** loads a recorded job so you can resume, retry failed/review clips,
  deep-verify, or view a redacted report even if the original video was moved.
  Queue priorities,
  rebuilding damaged databases, and benchmark commands remain CLI-only.

### Shell completion and man page

Install completion for your active shell via Typer:

```bash
psclip --install-completion
```

Print completion scripts explicitly for bash or zsh:

```bash
_TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION=1 psclip --show-completion bash
_TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION=1 psclip --show-completion zsh
```

Read the man page from a checkout or after Arch package installation:

```bash
man docs/psclip.1
```

## Why

I kept hitting the same wall with long local videos. Cloud converters wanted the file uploaded to someone else's server. Clipping tools produced output with no size guarantee. And anything that died halfway through a two-hour encode left me guessing which parts were actually done.

ClipForge is built against that exact set of problems. The 4 MiB ceiling is a hard requirement, not a guideline, because it matches real upload and storage limits. Reliability leads because a tool that loses or corrupts eight hours of encoding is worse than no tool at all.

## Priority order

When goals conflict, this order decides:

1. **Reliability.** A finished clip is never reported as in-progress. A crash never corrupts output.
2. **Size enforcement.** A successful clip never crosses 4 MiB.
3. **Quality.** The best the size limit allows, checked with real metrics.
4. **Performance.** Tuned to whatever hardware is available.

If quality has to drop to meet the size limit, quality drops. The size limit itself never bends.

## A run in numbers

| Source length | Clips at 10 s default |
|---|---|
| 1 min | 6 |
| 10 min | 60 |
| 60 min | 360 |
| 120 min | 720 |

Clip indexes use 4 digits, so a 9,999-clip job (about 27 hours of footage) still sorts correctly. Longer jobs widen the padding automatically.

```mermaid
xychart-beta
    title "Clips produced per video length (10 s default)"
    x-axis ["1 min", "10 min", "60 min", "120 min"]
    y-axis "Clips" 0 --> 800
    bar [6, 60, 360, 720]
```

## Architecture

```text
                      ┌────────────┐
                      │    CLI     │  (Typer)
                      └─────┬──────┘
                            │
              ┌─────────────▼─────────────┐
              │  FTJM                     │  scheduler, retries,
              │  fault-tolerant           │  recovery, state
              │  job manager              │  machines, locks
              └──┬──────────┬──────────┬──┘
                 │          │          │
        ┌────────▼───┐ ┌────▼─────┐ ┌──▼──────────┐
        │  Planner   │ │ Encoder  │ │  Storage    │
        │  probe +   │ │  FFmpeg  │ │  SQLite +   │
        │  boundaries│ │  wrapper │ │  manifest   │
        └────────────┘ └────┬─────┘ └─────────────┘
                            │
                   ┌────────▼────────┐
                   │    Optimizer    │  bitrate budget,
                   │  Smart Balance  │  size loop, quality
                   └─────────────────┘  gate, ladder
        Monitoring (CPU, RAM, disk, thermal) runs alongside
```

The FTJM treats every clip as an independent unit. One clip failing never blocks the other 359. All retry, recovery, and locking behavior lives in this one module, which keeps the rest of the code simple.

## Processing pipeline

Job level:

```mermaid
flowchart TD
    A["User selects video(s)"] --> B["Input validation"]
    B --> C["FFprobe metadata analysis"]
    C --> D["Compatibility report"]
    D --> E["Duplicate job check + lock"]
    E --> F["Calculate clip boundaries"]
    F --> G["Create job + clips in SQLite"]
    G --> H["Run per-clip pipeline for every PENDING clip"]
    H --> I["Final report + manifest"]
    I --> J["Selective retry later (optional)"]
```

Per clip:

```mermaid
flowchart TD
    A["Pick next PENDING clip"] -->|"none left"| Z["Done: write report"]
    A --> B["Compute bitrate budget"]
    B --> C["Encode to .part file"]
    C --> D{"FFmpeg succeeded?"}
    D -->|"No"| E{"Error class"}
    E -->|"Permanent"| X["Mark FAILED, skip"]
    E -->|"Fatal job-level"| Y["Stop job safely: PAUSED"]
    E -->|"Transient"| F{"Fault retries left?"}
    F -->|"Yes"| C
    F -->|"No"| X
    D -->|"Yes"| G{"Size within max?"}
    G -->|"No"| H{"Size attempts left?"}
    H -->|"Yes"| I["Recalculate bitrate"]
    I --> C
    H -->|"No"| J{"Degradation ladder allowed?"}
    J -->|"Yes"| K["Apply next ladder step"]
    K --> C
    J -->|"No"| X
    G -->|"Yes"| L["Validate output with ffprobe"]
    L --> M{"Valid?"}
    M -->|"No"| F
    M -->|"Yes"| N["Quality check"]
    N --> O{"Quality acceptable?"}
    O -->|"Yes"| P["Atomic publish: COMPLETED"]
    O -->|"No"| Q["Atomic publish: NEEDS_REVIEW"]
    P --> A
    Q --> A
    X --> A
```

One hard cap applies across the whole loop: a clip gets at most 8 total FFmpeg runs, no matter how they are spent. Runaway loops are structurally impossible.

### Boundary math

Boundaries are computed in integer microseconds, never float seconds, so clip 360 lands exactly where it should instead of drifting a frame at a time. Intervals are half-open: `[start, end)`. A frame sitting exactly on a boundary belongs to the next clip, which removes both duplicate and missing frames. Re-encoding with input-seek keeps cuts frame-accurate; stream copy is not used because it only cuts on keyframes.

A video 605 seconds long ends with a 5-second tail. A video 600.2 seconds long would produce a 0.2-second tail, which is useless. The tail policy (`keep`, `merge_into_previous`, or `drop`) handles that case explicitly, with 1 second as the default minimum tail size.

## The 4 MiB budget

The hard limit is exactly 4,194,304 bytes. Targeting that number precisely is fragile: containers add overhead and encoders overshoot. So every clip aims 5% lower, at an internal target of 3,984,589 bytes (about 3.80 MiB), and the audio bitrate is subtracted first.

```text
max_bytes     = 4,194,304
target_bytes  = max_bytes × (1 − 0.05)            = 3,984,589
audio_bytes   = audio_bps × duration ÷ 8
video_bps     = (target_bytes − audio_bytes) × 8 ÷ duration
```

Worked example, one 10-second clip with stereo 64 kbps audio:

```text
audio_bytes = 64,000 × 10 ÷ 8            = 80,000
video_bps   = (3,984,589 − 80,000) × 8 ÷ 10 ≈ 3,123,671 bps ≈ 3.12 Mbps
```

```mermaid
pie showData
    title "Where one 4 MiB clip goes (10 s, stereo audio)"
    "Video stream" : 3904589
    "Audio stream" : 80000
    "Safety margin" : 209715
```

Audio scales with channel count, since 5.1 audio quietly eats a large slice of the budget:

| Channels | Audio bitrate | 10 s cost |
|---|---|---|
| Mono | 40 kbps | ~50 KB |
| Stereo | 64 kbps | 80 KB |
| 5.1 | 160 kbps | 200 KB |
| 7.1 | 224 kbps | 280 KB |

### Is the budget even possible?

Before encoding anything, ClipForge estimates feasibility as bits-per-pixel-per-frame:

```text
bpp = video_bps ÷ (width × height × fps)
```

| Source | bpp at 3.12 Mbps | Meaning |
|---|---|---|
| 1080p, 30 fps | 0.050 | Usually comfortable |
| 4K, 60 fps | 0.0063 | Very tight; low quality or degradation expected |

The thresholds (roughly: 0.04+ comfortable, 0.02 to 0.04 tight, below 0.02 risky) are starting values and will be calibrated against real footage. `psclip split --dry-run` shows this estimate per video, so a risky job is visible before any time is spent on it.

## Smart Balance: quality under a size cap

Smart Balance has a precise meaning: the best quality that fits the size limit, and no clip below the quality floor ever counts as "success".

- The encoder runs in constrained-quality mode (CRF plus a bitrate ceiling), so simple clips can come out smaller than the budget, which is a good outcome, not a problem.
- The starting CRF depends on resolution and bpp class, and never exceeds a configurable maximum.
- If an encode comes back over size, the bitrate is recalculated (always at least 3% lower) and the clip retries, up to 4 size attempts.
- Two consecutive oversize results promote the clip to two-pass rate control, which is slower but lands the size accurately.
- If output lands well under budget yet still fails the quality gate, the CRF drops and one more attempt runs. The balance works in both directions.

### Quality gates

| Tier | Metric | Cost on the target hardware | Default |
|---|---|---|---|
| 0 | Size and ffprobe validity | negligible | Always on |
| 1 | SSIM or PSNR | low to medium | On |
| 2 | VMAF (needs `libvmaf`) | high | Optional |

Sampling is configurable (`--quality-sample N`), so VMAF can run on every 5th clip instead of every clip. A clip that passes the size check but fails its quality gate is kept on disk and marked `NEEDS_REVIEW`. It does not count as completed.

### Degradation ladder

Some footage cannot fit 4 MiB at original quality. 4K 60 fps high-motion video is the obvious case. What happens then is a policy, not a surprise:

```mermaid
flowchart LR
    S["Over size after all\nSmart Balance attempts"] --> L0{"Policy allows\nmore steps?"}
    L0 -->|"Step 1"| F["Halve FPS\n(only if source ≥ 48 fps)"]
    F --> S2["Re-encode"]
    S2 -->|"still over"| L1{"Policy allows\ndownscale?"}
    L1 -->|"Step 2"| D["Downscale one standard step\n2160 → 1440 → 1080 → 720"]
    D --> S3["Re-encode"]
    S3 -->|"still over"| X["FAILED_SIZE"]
```

The default policy is `fail`, because preserving resolution and frame rate is the point of this tool. Choosing `--on-oversize fps`, `downscale`, or `both` opens the ladder. Every degradation is recorded in the manifest and report.

## Fault tolerance

Each clip is an independent unit. The job runs until every clip reaches a terminal state, or a fatal job-level error appears.

### Retry schedule

| Attempt | Action |
|---|---|
| 1 | Initial processing |
| 2 | First retry |
| 3 | Second retry |
| 4 | Third retry |
| After 4 fails | Mark `FAILED`, skip, move on |

Retries wait 2, then 5, then 10 seconds, and adjust with the error: suspected out-of-memory lowers threads and frame lag; a hardware encoder failure falls back to software VP9; a signal kill retries unchanged.

### Three separate counters

| Counter | Counts | Max | When exhausted |
|---|---|---|---|
| `size_attempts` | Successful encodes that came back over size | 4 | Degradation ladder, else `FAILED_SIZE` |
| `fault_retries` | Crashes, timeouts, invalid output, IO errors | 3 | `FAILED` |
| `total_encodes` | Every FFmpeg run of any kind | 8 | `FAILED_LIMIT` |

Keeping size tuning and fault retries separate matters: an oversized clip burning through its size budget should leave fault retries untouched for a real crash later.

### Error classification

| Class | Examples | Action |
|---|---|---|
| Tunable | Oversize output, quality below threshold | Handled by the optimizer, no fault retry spent |
| Transient | FFmpeg crash, timeout, temp write error, timing mismatch | Retry per the schedule above |
| Permanent (clip) | Undecodable corrupt data, invalid parameters | No retry, straight to `FAILED`, job continues |
| Fatal (job) | Disk full, unwritable output, missing FFmpeg | Job pauses safely, completed clips protected, clear message |

Classification comes from FFmpeg exit codes and stderr patterns, kept in one module so patterns are easy to extend. A `--tolerate-corruption` flag adds one lenient attempt (`-err_detect ignore_err`) for clips sitting in a corrupt region; whatever comes out is marked `NEEDS_REVIEW`.

### Watchdogs and corrupt regions

Each FFmpeg pass has a stall timeout of `max(60 s, clip duration × timeout_factor)` and an independent wall-clock deadline of three times the stall timeout, capped at one hour. A timeout sends SIGTERM, followed by SIGKILL after a five-second grace period if needed. A job can plan up to 20,000 clips. For longer inputs, increase the clip duration or split the source into smaller time ranges.

`max_ram_mb` adjusts encoding settings based on a pre-encode RAM check. Use OS-level isolation and memory limits when processing untrusted media.

Corruption detection is realistic about what is possible upfront: a quick check validates headers and stream info, and a `--deep-scan` flag can decode the whole file when wanted. Containment handles the rest: if clip #137 falls in a corrupt region, only clip #137 fails. The other 359 finish normally.

## Pause, resume, recovery

Ctrl+C does a graceful shutdown: stop starting new clips, terminate the active FFmpeg process group, clean up the active `.part` file, leave completed clips untouched, commit the `INTERRUPTED` state to the database, and exit with code 130.

Resume (`psclip resume <input> [--output DIR]`, or rerunning `split` on the same job) then:

1. Loads the job from SQLite
2. Checks the input fingerprint and refuses if the source file changed
3. Checks each published clip's file type, size, and stored SHA-256
4. Queues missing, changed, or legacy unhashed clips for re-encoding. Existing unverified files are preserved in `.clipforge-quarantine-*` folders.
5. Cleans up orphan `.part` files
6. Moves interrupted clips back to `PENDING`
7. Leaves `FAILED` clips alone; those need an explicit `retry --failed`
8. Processes the remaining pending clips

### Atomic publish

Encodes write to `<output_dir>/.clipforge_tmp/clip_0042.webm.part`. The temp folder lives inside the output folder, same filesystem, so the final step is a true atomic rename: verify, `fsync`, `os.replace()`. A `.part` file can never appear in a report as a completed clip.

### Locks and duplicates

Each job holds an `flock` on its output folder, so a second process on the same job fails fast with a clear error. Starting a job whose input fingerprint, output folder, and config all match an existing one triggers a prompt: resume, start fresh, or cancel.

### Disk space

Before a job starts, the estimated total (`clip_count × max_bytes × 1.05` plus temp margin) is checked against free space, and a short job is refused rather than dying at clip 300. At runtime, every clip starts with a free-space check; dropping below the threshold pauses the whole job with completed clips intact.

## State machines

Job:

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> ANALYZING
    ANALYZING --> QUEUED
    QUEUED --> PROCESSING
    PROCESSING --> COMPLETED
    PROCESSING --> COMPLETED_WITH_ISSUES
    PROCESSING --> PAUSED: fatal error / user pause
    PROCESSING --> CANCELLED
    PROCESSING --> FAILED: unreadable input
    PROCESSING --> INTERRUPTED: Ctrl+C or crash
    PAUSED --> PROCESSING: resume
    INTERRUPTED --> PROCESSING: resume
```

Clip:

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> ENCODING
    ENCODING --> VERIFYING
    ENCODING --> RETRYING: transient fault
    RETRYING --> ENCODING
    VERIFYING --> COMPLETED
    VERIFYING --> NEEDS_REVIEW: quality gate fail / timing mismatch
    ENCODING --> FAILED: permanent error or retries exhausted
    ENCODING --> FAILED_SIZE: 4 MiB not achievable
    ENCODING --> SKIPPED: user skip / tail policy drop
    COMPLETED --> [*]
```

After a crash, any clip found in `ENCODING`, `VERIFYING`, or `RETRYING` resets to `PENDING`, with its `.part` file cleaned up. A job that finishes with some failed or review clips reports `COMPLETED_WITH_ISSUES` and exits 1, so scripts can react.

## What lands on disk

| What | Where |
|---|---|
| Config | `~/.config/clipforge/config.yaml` |
| Database | `~/.local/share/clipforge/clipforge.db` |
| Logs | `~/.local/state/clipforge/logs/` |
| Output | `--output DIR`, or `./<video_name>/` by default |
| Temp `.part` files | `<output_dir>/.clipforge_tmp/` |

SQLite runs in WAL mode with foreign keys on and `synchronous=NORMAL`, so a crash mid-job leaves a consistent database. Four tables hold the state:

| Table | Holds |
|---|---|
| `jobs` | Input path, fingerprint (size plus SHA-256 of first/middle/last 1 MiB), config snapshot, probe summary, status |
| `clips` | One row per clip: boundaries, status, size, SHA-256, all three counters, error class and code, quality score |
| `attempts` | One row per encode: parameters used, result, size, exit code, last 2 KB of stderr |
| `events` | Timestamped log of state changes, level, and message |

State changes commit in a single transaction before the file rename happens. If the database itself is ever damaged, `psclip verify --rebuild` rebuilds state from `manifest.json` and the files on disk. Logs and SQLite store bounded FFmpeg diagnostics. ClipForge validates report and manifest files up to 64 MiB and supports legacy files without a schema version.

## CLI

Built with Typer: 16 subcommands, auto-help, shell completion.

| Command | Function |
|---|---|
| `psclip info` | System and version information |
| `psclip doctor` | FFmpeg, FFprobe, codec, libvmaf, VAAPI diagnostics |
| `psclip probe <file>` | Video metadata and compatibility report (`--deep-scan`, `--json`) |
| `psclip split <file>` | Split and encode; `--dry-run` plans only |
| `psclip batch <paths...>` | Multiple videos and folders (`--recursive`, `--yes`) |
| `psclip queue` | Queue list, pause, resume, priority |
| `psclip status [input]` | Job and clip status (`--job-id`, `--json`) |
| `psclip resume <input>` | Resume an interrupted job (`--output`, `--deep-verify`) |
| `psclip retry <input>` | Selective retry (`--failed`, `--needs-review`, `--profile`) |
| `psclip reprocess <input>` | Re-encode specific clips (`--clip N`, `--clips A-B`, `--force`) |
| `psclip verify <input>` | Output integrity check (`--deep`, `--rebuild`) |
| `psclip cancel [input]` | Cancel a paused or interrupted job (`--job-id`) |
| `psclip report [input]` | Print or export the report (`--job-id`, `--export`, `--redact`, `--json`) |
| `psclip config` | Show and validate config (`--path`, `--file`, `--json`) |
| `psclip benchmark [input]` | Encode sample clips, report time, size, RAM, temperature |
| `psclip clean <dir>` | Preview orphan encoding files in a job with a manifest. Use `--yes` to delete or `--input <file>` to select a job directory. |

Completed clips are protected by default: re-encoding one requires an explicit `--clip N --force`, and a fresh output replaces the old one only after the new version passes verification. Reprocessing or retrying an input whose fingerprint changed is refused.

```bash
psclip probe video.mp4
psclip split video.mp4 --duration 10 --max-size 4MiB --dry-run
psclip split video.mp4 --duration 10 --max-size 4MiB --output ./converted
psclip batch ./videos/ --recursive --duration 10
psclip retry video.mp4 --output ./converted --failed
psclip reprocess video.mp4 --output ./converted --clip 17 --force --profile best
```

To lower the size limit for batch jobs, set `output.max_size` in the ClipForge config.

Exit codes, for scripting:

| Code | Meaning |
|---|---|
| 0 | All clips completed |
| 1 | Job finished, some clips failed or need review |
| 2 | Usage or invalid arguments |
| 3 | Dependency missing (FFmpeg, and so on) |
| 4 | Fatal error (disk full, database failure) |
| 130 | Interrupted by user |

FFmpeg always runs with an argument list, never a shell string. Filenames with spaces, quotes, or a leading dash are handled safely with `--` and a `file:` prefix.

## Terminal dashboard

```text
╔══════════════════════════════════════════════════╗
║                  CLIPFORGE v2                    ║
║            OFFLINE VIDEO PROCESSOR               ║
╠══════════════════════════════════════════════════╣
║ Input:  holiday_video.mp4                        ║
║ Duration: 00:10:00   1920x1080   30 fps          ║
║ Output: WebM / VP9 / Opus   Profile: balanced    ║
╠══════════════════════════════════════════════════╣
║ Progress: 47 / 60     [███████████████░░░░] 78%  ║
║ ETA: 00:06:40         Elapsed: 00:23:10          ║
║                                                  ║
║ Current: clip_0048.webm                          ║
║ Attempt: size 2/4 · fault 0/3                    ║
║ Size: 3.42 MiB / 4.00 MiB (target 3.80)          ║
╠══════════════════════════════════════════════════╣
║ CPU 62%   RAM 1.1 GB   Temp 71C   Disk 38 GB free║
╠══════════════════════════════════════════════════╣
║ Completed 47 · Active 1 · Pending 12             ║
║ Failed 0 · Needs review 0                        ║
╚══════════════════════════════════════════════════╝
```

The counters obey one rule: `completed + active + pending + failed + review = total`. When stdout is not a TTY (pipes, cron), the dashboard switches to plain log lines with `--no-dashboard`, and `--json-progress` gives machine-readable progress.

## Configuration

One YAML file at `~/.config/clipforge/config.yaml`, validated with pydantic. CLI flags override config, config overrides built-in defaults. A wrong value produces a clear error, not a mystery.

```yaml
version: 2

processing:
  clip_duration_seconds: 10
  tail_policy: merge_into_previous
  min_tail_seconds: 1.0
  seek_mode: fast
  fps_mode: preserve

output:
  container: webm
  video_codec: libvpx-vp9
  audio_codec: libopus
  max_size: 4MiB
  safety_margin_percent: 5
  profile: balanced
  on_oversize: fail
  audio_channels: keep
  hdr: keep

optimizer:
  size_attempts: 4
  max_total_encodes: 8
  crf_start: auto
  crf_max: 45
  two_pass_fallback: true

quality:
  metric: ssim
  sample_every: 1
  ssim_min: 0.95
  vmaf_min: 80

fault_tolerance:
  fault_retries: 3
  retry_delays_seconds: [2, 5, 10]
  timeout_factor: 20
  tolerate_corruption: false

performance:
  concurrent_jobs: 1
  ffmpeg_threads: 3
  hw_accel: off
  max_ram_mb: 1500
  thermal_pause_celsius: 90

paths:
  database: ~/.local/share/clipforge/clipforge.db
  logs: ~/.local/state/clipforge/logs
```

Hardware acceleration is off by default. Hardware VP9 encoders usually trade quality for speed, and on the target hardware (an i3-1215U with Intel UHD graphics) support depends on the driver and FFmpeg build. `psclip doctor` reports what is available; `--hw-accel auto` opts in with a software fallback. A `benchmark` command encodes a few sample clips under different profiles and thread counts so the defaults get tuned on real numbers instead of guesses.

## Output files

`manifest.json`, updated atomically after every clip:

```json
{
  "job_id": 1,
  "input_path": "/path/to/holiday_video.mp4",
  "state": "COMPLETED",
  "clip_count": 60,
  "total_clips": 60,
  "completed_clips": 60,
  "failed_clips": 0,
  "review_clips": 0,
  "clips": [
    {
      "index": 1,
      "path": "/path/to/holiday_video/clip_0001.webm",
      "start_us": 0,
      "duration_us": 10000000,
      "size_bytes": 3741920,
      "sha256": "...",
      "state": "COMPLETED",
      "crf": 32,
      "two_pass": false,
      "size_attempts": 1,
      "fault_retries": 0,
      "total_encodes": 1,
      "degradation": [],
      "quality_metric": "ssim",
      "quality_score": 0.967,
      "quality_threshold": 0.95,
      "error": null
    }
  ]
}
```

Use `psclip report --output <job-dir> --redact --export share.json` to share clip states and counts without local paths, commands, or diagnostic text. Export replaces an existing destination atomically. Select a local job by input or `--job-id` to get recovery advice from SQLite.

`report.json`, written when the job ends:

```json
{
  "job_id": 1,
  "input_path": "/path/to/holiday_video.mp4",
  "output_dir": "/path/to/holiday_video",
  "state": "COMPLETED_WITH_ISSUES",
  "expected_clips": 60,
  "completed_clips": 58,
  "review_clips": 1,
  "failed_clips": 1,
  "failures": [
    { "index": 17, "state": "FAILED", "error": "Invalid data found when processing input", "quality_metric": null, "quality_score": null }
  ],
  "total_encodes": 71,
  "largest_clip": { "index": 42, "path": "/path/to/holiday_video/clip_0042.webm", "size_bytes": 3912331 },
  "total_time_seconds": 1388.42,
  "degraded_clips": 0,
  "recovery_command": "psclip retry \"/path/to/holiday_video.mp4\" --output \"/path/to/holiday_video\" --failed"
}
```

The terminal summary at the end names the exact command to rerun for whatever failed.

## Privacy and safety

- No cloud upload, no telemetry, no automatic external requests. Network use is limited to installing the tool.
- The input file is treated as read-only and is never moved, modified, or deleted.
- Input and output paths that overlap are refused outright.
- Subprocesses run from argument lists only; no shell interpolation anywhere.
- Output paths are confined to the chosen output folder; traversal is blocked.
- Database and logs carry user-only permissions (0600 files, 0700 directories).

## Project layout

```text
ClipForge/
├── src/clipforge/
│   ├── cli/            # Typer commands, option parsing, exit codes
│   ├── core/           # models, config, errors, constants
│   ├── probe/          # ffprobe wrapper, metadata, compatibility report
│   ├── planner/        # boundary calculation, tail policy, feasibility
│   ├── encoding/       # ffmpeg command builder, profiles, runner, progress parser, verify
│   ├── optimizer/      # budget, size loop, ladder, quality metrics
│   ├── manager/        # FTJM: scheduler, retry, error classifier, recovery, locks
│   ├── storage/        # SQLite, migrations, manifest writer
│   ├── monitoring/     # CPU/RAM/disk/thermal, Rich dashboard, rotating logs, counters
│   ├── reporting/      # report.json, terminal summaries
│   └── utils/          # paths, hashing, fsync/atomic helpers, time utils
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/       # generated test videos (built by script, not committed)
├── scripts/            # make_fixtures.sh
├── docs/               # design specs, plans, psclip.1 man page
├── PKGBUILD            # Arch Linux package definition
├── CHANGELOG.md        # release history
├── pyproject.toml
├── README.md
└── LICENSE
```

## Testing approach

CI tests Python 3.11 against the direct dependency floors and Python 3.12–3.14 against the hash-pinned runtime lock, which includes the TUI extra. To refresh the runtime lock, run `uv pip compile --extra tui --universal --python-version 3.11 --generate-hashes --no-header --no-annotate pyproject.toml -o requirements/runtime.txt`. To refresh the build lock, omit `--extra tui` and use `requirements/build.in` as input and `requirements/build.txt` as output. CI audits both locks and the minimum runtime resolution with `pip-audit`. The Arch job records the distribution media package versions and exercises an installed package.

Test videos are generated with FFmpeg's synthetic sources, so the repo never carries large media files. Fixtures cover plain 1080p30, a noise-stressed worst case for size, truncated and mid-file-corrupt files, VFR, rotated phone video, HDR, and multichannel audio.

The unit tests concentrate on pure logic where bugs are cheapest to catch: boundary math (integer, half-open, tail policy), the bitrate budget formula, recalculation behavior (always at least 3% lower), the error classifier, state machine transitions, and the counter caps.

Reliability tests simulate the ugly cases directly: interrupting mid-encode and resuming, `kill -9` on FFmpeg, a full disk on a small tmpfs, a changed input file between runs, duplicate jobs, a corrupted database, and orphan `.part` cleanup.

The v1.0 acceptance bar:

1. A 10-minute 1080p30 video produces 60 clips, all at or under 4 MiB.
2. Resume after a mid-job interruption re-encodes nothing that was finished and misses nothing.
3. In a video with one corrupt region, only the affected clips fail.
4. Peak RAM on 1080p stays within the target.
5. Report, manifest, and database agree with each other.

## Roadmap

Each milestone ends with a tool that actually runs.

| # | Milestone | Delivers | Done when |
|---|---|---|---|
| M0 | Setup | Repo, pyproject, Typer skeleton, `doctor` | `doctor` detects FFmpeg, FFprobe, libvpx, libopus |
| M1 | Probe + planner | `probe`, `split --dry-run` | Boundary unit tests pass (tail, VFR flags, start time) |
| M2 | MVP encode | One video to clips, basic size check and retry, no database | 10-min test video yields 60 clips, all ≤ 4 MiB |
| M3 | Optimizer | Budget, CQ mode, size loop, two-pass fallback, ladder, SSIM gate | Predictable behavior on noisy and 4K fixtures; caps enforced |
| M4 | Persistence | SQLite, state machines, atomic publish, manifest, resume | Ctrl+C then resume, zero duplicate encodes |
| M5 | Fault tolerance | Error classifier, fault retries, watchdog, `retry`, `reprocess`, `verify` | Kill-test and corrupt-test pass |
| M6 | Batch + queue + dashboard | `batch`, `queue`, Rich dashboard, locks | Multi-video job stable |
| M7 | Performance | Resource monitor, thermal guard, `benchmark`, profile tuning | Defaults finalized from real numbers |
| M8 | Hardening | Full test matrix, docs, error message polish | Acceptance criteria above pass |
| M9 | Packaging | PKGBUILD, pipx, man page, completion | Clean install on Arch |

All milestones M0 through M9 are complete in v1.0.0.

## Honest limits

- Not every 10-second clip fits 4 MiB at original quality. Smart Balance keeps the loss controlled and flags anything below the quality floor rather than pretending it succeeded.
- WebM/VP9/Opus does not carry every source format. 4:2:2 and 4:4:4 chroma convert to 4:2:0, 10-bit needs VP9 Profile 2 (narrow player support), and HDR is kept with a warning in v1.0.
- Independent clips are separate files. Back-to-back gapless playback is not guaranteed, since Opus pre-skip can leave a small discontinuity at boundaries.
- Encoding speed depends on resolution, motion, profile, thread count, and CPU temperature. An hour of video is 360 clips, so realistic ETAs matter and the dashboard shows them.
- Numbers marked as tunable (CRF ranges, thresholds, timeout factor, thread counts) are starting values. They get finalized from benchmarks on the target hardware, not from theory.

## License

GPL-3.0. See [LICENSE](LICENSE).

One caveat worth knowing: FFmpeg's own licensing is build-dependent, and builds with GPL components carry different terms than minimal ones. The diagnostics in `psclip doctor` report which build you are running with.
