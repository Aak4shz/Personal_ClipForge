<div align="center">

# Personal ClipForge

**Offline video splitter that cuts any local video into fixed-length WebM clips, each one capped at 4 MiB.**

![License](https://img.shields.io/badge/license-GPL--3.0-blue)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Platform](https://img.shields.io/badge/platform-Linux-lightgrey)
![Status](https://img.shields.io/badge/status-v2.0.0_stable-brightgreen)

</div>

> **[Stable release v2.0.0](https://github.com/Aak4shz/Personal_ClipForge/releases/tag/v2.0.0).** This checkout prepares v2.1.0, where `psclip` opens the terminal workspace directly. See [CHANGELOG.md](CHANGELOG.md) and the [`psclip` man page](docs/psclip.1).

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
- [Terminal workspace](#terminal-workspace)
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

On Linux, install Python 3.11+, pipx, and your distribution's FFmpeg with FFprobe, VP9
(`libvpx-vp9`), and Opus (`libopus`). FFmpeg 7.1.6 is the audited baseline. CI also
exercises the versions shipped by Ubuntu 24.04 and Arch Linux.

Download the wheel from the v2.1.0 release assets once published, then install it from
the folder containing the wheel.

```bash
pipx install ./personal_clipforge-2.1.0-py3-none-any.whl
```

From a source checkout, use `pipx install .`. Then run `psclip` to open the workspace.

Arch Linux users can install the release's `personal-clipforge-2.1.0-1-any.pkg.tar.zst`
with `sudo pacman -U`. The Arch package includes the workspace, its media dependencies
through pacman, and the [man page](docs/psclip.1).

Verify release assets against `SHA256SUMS` from the same release. Releases also include
a Python dependency SBOM and the Arch FFmpeg, VP9, and Opus package versions.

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
                      │ Workspace  │  (Textual)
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

The thresholds (roughly: 0.04+ comfortable, 0.02 to 0.04 tight, below 0.02 risky) are starting values and will be calibrated against real footage. **Preview split** shows this estimate, so a risky job is visible before any time is spent on it.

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

Corruption detection is realistic about what is possible upfront: a quick check validates headers and stream info, and a full decode can reveal damage later in the file. Containment handles the rest: if clip #137 falls in a corrupt region, only clip #137 fails. The other 359 finish normally.

## Pause, resume, recovery

**Stop** (Ctrl+X) interrupts the current operation. ClipForge stops launching clips, terminates the active FFmpeg process group, cleans up the active `.part` file, and records the job as `INTERRUPTED`. Completed clips stay on disk.

When you open **Jobs**, select an interrupted job, and choose **Resume**, ClipForge:

1. Loads the job from SQLite
2. Checks the input fingerprint and refuses if the source file changed
3. Checks each published clip's file type, size, and stored SHA-256
4. Queues missing, changed, or legacy unhashed clips for re-encoding. Existing unverified files are preserved in `.clipforge-quarantine-*` folders.
5. Cleans up orphan `.part` files
6. Moves interrupted clips back to `PENDING`
7. Leaves `FAILED` clips for **Retry**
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

State changes commit in a single transaction before the file rename happens. The manifest preserves the published clip records independently of the database. Logs and SQLite store bounded FFmpeg diagnostics. ClipForge validates report and manifest files up to 64 MiB and supports legacy files without a schema version.

## Terminal workspace

1. Run `psclip`. Choose a video with **Browse** (Ctrl+O), or paste its path into
   **Video File**.
2. Set **Output Folder** and **Seconds per clip** if you want to override the defaults.
3. Choose **Preview split** to see the boundaries and estimated size. Choose **Start
   split** to encode. To process multiple files, use **Add to batch** and **Review batch**.
4. Open **Jobs** to select a recorded job and choose **Resume**, **Retry**, **Verify**,
   or **Report**. Use **Pause** to finish the active clip before suspending a single job,
   or **Stop** (Ctrl+X) to interrupt the current operation. Use Ctrl+Q to quit.

If KDE Konsole prompts when you drop files, choose **Paste Location**, or use **Browse**.
The workspace shows the active phase, attempt, clip progress, encoding speed, ETA, and
completed, failed, and review counts. If FFmpeg or FFprobe is missing, the workspace
shows what to install.

### GIF and WhatsApp sticker exports

Open **Jobs**, choose a saved job, then **GIF / Stickers**. Select completed clips
with Space and use the format button to cycle through **GIF**, **Sticker**, and
**Both**. Enter a range relative to each clip (stickers require at most 10 seconds).
Choose **Source: Original (HQ)** to export directly from the recorded video after
checking its path and identity. Review the range and source before confirming.
The preview buttons use `ffplay` and need a graphical display.

Exports are written to `gifs/` and `stickers/` beside the clips. Choose keep,
replace, or copy for existing files. **Stop** (or Ctrl+X) preserves completed
exports; **Retry unsuccessful** uses the saved `exports.json` queue, including
after reopening the job. Original videos and split counts are unchanged.

GIF defaults to a maximum width of 960px, up to 20 FPS and an 8 MiB balanced size limit. If it exceeds the limit, ClipForge retries with lower FPS and adaptive resolution while preserving the selected duration. Change **GIF max MiB** (0 = HQ with 256 MiB safety cap) to choose a different limit. A successful balanced GIF never exceeds the selected cap; if the available quality settings cannot fit it, choose a shorter range or higher limit. To regenerate an existing large GIF, choose Copy or Replace. Sticker export requires
FFmpeg's `libwebp_anim` encoder and starts at WebP quality 90. If an export cannot
fit the 512,000-byte limit at the configured quality floor, select a shorter range.
Use a compatible animated sticker pack importer on your phone.
[Export settings and verification](WhatsApp%20gifs-sticker.md)

## Configuration

One YAML file at `~/.config/clipforge/config.yaml`, validated with pydantic. Workspace inputs override the corresponding config settings. Config values override built-in defaults.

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

Hardware acceleration is off by default. Hardware VP9 encoders usually trade quality for speed, and on the target hardware (an i3-1215U with Intel UHD graphics) support depends on the driver and FFmpeg build. Set `performance.hw_accel: auto` to opt in with a software fallback.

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

Use **Jobs → Report** to view a redacted summary without local paths or diagnostic text.
The internal `report --export` command creates a fresh file. Use
`--replace-export` to replace an existing ClipForge report.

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
  "recovery_action": "Open Jobs, select this job, then choose Retry."
}
```

The recovery action tells you which workspace button to use.

## Privacy and safety

- No cloud upload, no telemetry, no automatic external requests. Network use is limited to installing the tool.
- The input file is treated as read-only and is never moved, modified, or deleted.
- Input and output paths that overlap are refused outright.
- Subprocesses run from argument lists only; no shell interpolation anywhere.
- Output paths are confined to the chosen output folder; traversal is blocked.
- Database and logs carry user-only permissions (0600 files, 0700 directories).
- Split clips omit source tags and chapters. Keep job folders under your control
  and use OS-level isolation for untrusted media.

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

CI tests Python 3.11 against the direct dependency floors and Python 3.12–3.14 against the hash-pinned runtime lock. To refresh the runtime lock, run `uv pip compile --universal --python-version 3.11 --generate-hashes --no-header --no-annotate pyproject.toml -o requirements/runtime.txt`. To refresh the build lock, use `requirements/build.in` as input and `requirements/build.txt` as output. CI audits both locks and the minimum runtime resolution with `pip-audit`. The Arch job records the distribution media package versions and exercises an installed package.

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

One caveat worth knowing: FFmpeg's own licensing is build-dependent, and builds with GPL components carry different terms than minimal ones.
