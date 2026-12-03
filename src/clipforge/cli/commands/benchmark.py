"""The ``benchmark`` command: machine profiling and settings recommendation (FR-BEN-02)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Annotated, Any, cast

import typer
from rich.console import Console
from rich.table import Table

from clipforge.cli.options import load_cli_config
from clipforge.core.config import (
    BenchmarkMeasurement,
    MachineRecommendation,
    ProfileName,
    recommend_performance_settings,
)
from clipforge.core.constants import TARGET_CLIP_SIZE_BYTES, ExitCode
from clipforge.core.errors import DependencyError, UsageError
from clipforge.encoding.builder import build_clip_command
from clipforge.encoding.profiles import get_profile
from clipforge.encoding.runner import detect_vaapi_device, run_encode
from clipforge.monitoring.sampler import read_max_temperature_celsius
from clipforge.optimizer.budget import calculate_budget, default_audio_bitrate_bps
from clipforge.probe.ffprobe import FFprobeError, run_ffprobe
from clipforge.probe.metadata import ProbeData, normalize
from clipforge.utils.paths import ensure_private_dir, state_home


def _parse_profiles(raw: str) -> list[ProfileName]:
    items = [p.strip() for p in raw.split(",") if p.strip()]
    if not items:
        raise UsageError(
            what="empty --profiles list",
            meaning="at least one profile is required",
            fix="use --profiles fast,balanced,best",
        )
    valid = {"fast", "balanced", "best"}
    seen: list[ProfileName] = []
    for item in items:
        if item not in valid:
            raise UsageError(
                what=f"invalid profile '{item}'",
                meaning="profile must be 'fast', 'balanced', or 'best'",
                fix="use --profiles fast,balanced,best",
            )
        p = cast(ProfileName, item)
        if p not in seen:
            seen.append(p)
    return seen


def _parse_threads(raw: str) -> list[int]:
    items = [t.strip() for t in raw.split(",") if t.strip()]
    if not items:
        raise UsageError(
            what="empty --threads list",
            meaning="at least one thread count is required",
            fix="use --threads 1,2,3,4",
        )
    parsed: list[int] = []
    for item in items:
        try:
            val = int(item)
        except ValueError as exc:
            raise UsageError(
                what=f"invalid thread count '{item}'",
                meaning="thread counts must be positive integers",
                fix="use --threads 1,2,3,4",
            ) from exc
        if val < 1:
            raise UsageError(
                what=f"invalid thread count '{item}'",
                meaning="thread counts must be >= 1",
                fix="use --threads 1,2,3,4",
            )
        if val not in parsed:
            parsed.append(val)
    return parsed


def _generate_sample_clip(sample_path: Path, duration_seconds: float) -> None:
    """Synthesize a deterministic 1080p30 sample clip inside XDG state dir (RULE-56)."""
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=1920x1080:rate=30:duration={duration_seconds:.3f}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_seconds:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        str(sample_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, shell=False)
    except OSError as exc:
        raise DependencyError(
            what="ffmpeg is not runnable",
            meaning=str(exc),
            fix="install FFmpeg and run `clipforge doctor`",
        ) from exc
    if proc.returncode != 0 or not sample_path.is_file():
        raise DependencyError(
            what="failed to generate synthetic benchmark clip",
            meaning=proc.stderr.strip().splitlines()[-1] if proc.stderr else "ffmpeg failed",
            fix="run `clipforge doctor` or pass an existing clip with --input",
        )


def _probe_sample(input_path: Path) -> ProbeData:
    if not input_path.is_file():
        raise UsageError(
            what=f"input file not found: {input_path}",
            meaning="benchmark --input must point to an existing media file",
            fix="check the path or omit --input to use a synthetic 1080p30 sample",
        )
    try:
        raw = run_ffprobe(input_path)
    except FFprobeError as exc:
        raise DependencyError(
            what=str(exc),
            meaning="ffprobe failed to inspect the benchmark sample",
            fix="run `clipforge doctor` to verify FFmpeg/FFprobe installation",
        ) from exc
    probe = normalize(raw, input_path)
    if not probe.has_video:
        raise UsageError(
            what=f"input has no video stream: {input_path}",
            meaning="benchmark requires a video stream",
            fix="pass a video file or omit --input",
        )
    return probe


def _run_benchmark_suite(
    probe: ProbeData,
    profiles: list[ProfileName],
    thread_counts: list[int],
    clip_seconds: float,
    work_dir: Path,
    use_vaapi: bool,
    vaapi_device: Path | None,
) -> list[BenchmarkMeasurement]:
    v = probe.primary_video
    source_h = v.display_height if (v and v.display_height) else (v.height if v else 1080)
    audio_bps = default_audio_bitrate_bps(2) if probe.has_audio else 0
    total_dur = probe.duration_seconds or clip_seconds
    sample_seconds = min(clip_seconds, total_dur)
    duration_us = max(1_000_000, round(sample_seconds * 1_000_000))
    budget = calculate_budget(
        duration_us=duration_us,
        audio_bps=audio_bps,
        target_bytes=TARGET_CLIP_SIZE_BYTES,
        height=source_h,
    )

    measurements: list[BenchmarkMeasurement] = []
    for profile in profiles:
        settings = get_profile(profile)
        for threads in thread_counts:
            part_path = work_dir / f"bench_{profile}_t{threads}.webm.part"
            passlog = work_dir / f"bench_{profile}_t{threads}_passlog"
            elapsed = 0.0
            peak_ram = 0.0
            size_bytes = 0
            success = True

            if settings.passes == 2 and not use_vaapi:
                p1_cmd = build_clip_command(
                    probe=probe,
                    start_us=0,
                    duration_us=duration_us,
                    video_bps=budget.video_bps,
                    output_part_path=part_path,
                    audio_bps=budget.audio_bps,
                    profile=profile,
                    crf=budget.crf,
                    threads=threads,
                    pass_number=1,
                    passlogfile=passlog,
                )
                p1_res = run_encode(
                    cmd=p1_cmd,
                    output_part_path=part_path,
                    clip_duration_seconds=sample_seconds,
                    is_analysis_pass=True,
                )
                elapsed += p1_res.duration_seconds
                peak_ram = max(peak_ram, p1_res.peak_ram_mb)
                if not p1_res.success:
                    success = False
                else:
                    p2_cmd = build_clip_command(
                        probe=probe,
                        start_us=0,
                        duration_us=duration_us,
                        video_bps=budget.video_bps,
                        output_part_path=part_path,
                        audio_bps=budget.audio_bps,
                        profile=profile,
                        crf=budget.crf,
                        threads=threads,
                        pass_number=2,
                        passlogfile=passlog,
                    )
                    p2_res = run_encode(
                        cmd=p2_cmd,
                        output_part_path=part_path,
                        clip_duration_seconds=sample_seconds,
                    )
                    elapsed += p2_res.duration_seconds
                    peak_ram = max(peak_ram, p2_res.peak_ram_mb)
                    size_bytes = p2_res.size_bytes
                    success = p2_res.success
            else:
                cmd = build_clip_command(
                    probe=probe,
                    start_us=0,
                    duration_us=duration_us,
                    video_bps=budget.video_bps,
                    output_part_path=part_path,
                    audio_bps=budget.audio_bps,
                    profile=profile,
                    crf=budget.crf,
                    threads=threads,
                    use_vaapi=use_vaapi,
                    vaapi_device=vaapi_device,
                )
                res = run_encode(
                    cmd=cmd,
                    output_part_path=part_path,
                    clip_duration_seconds=sample_seconds,
                )
                elapsed += res.duration_seconds
                peak_ram = max(peak_ram, res.peak_ram_mb)
                size_bytes = res.size_bytes
                success = res.success

            part_path.unlink(missing_ok=True)
            for p in work_dir.glob(f"bench_{profile}_t{threads}_passlog*"):
                p.unlink(missing_ok=True)

            temp_c = read_max_temperature_celsius()
            measurements.append(
                BenchmarkMeasurement(
                    profile=profile,
                    threads=threads,
                    clip_seconds=sample_seconds,
                    elapsed_seconds=round(elapsed, 3),
                    size_bytes=size_bytes,
                    peak_ram_mb=round(peak_ram, 2),
                    temperature_c=round(temp_c, 1) if temp_c is not None else None,
                    success=success,
                )
            )
    return measurements


def _render_report(
    console: Console,
    probe: ProbeData,
    measurements: list[BenchmarkMeasurement],
    rec: MachineRecommendation,
    hw_mode: str,
    use_vaapi: bool,
) -> None:
    v = probe.primary_video
    w = v.display_width if (v and v.display_width) else (v.width if v else 1920)
    h = v.display_height if (v and v.display_height) else (v.height if v else 1080)
    fps = float(v.avg_frame_rate) if (v and v.avg_frame_rate) else 30.0
    sample_s = measurements[0].clip_seconds if measurements else 0.0
    cpus = os.cpu_count() or 1
    backend = "vp9_vaapi" if use_vaapi else "libvpx-vp9"

    console.print(
        f"[bold cyan]clipforge benchmark[/bold cyan] "
        f"({w}x{h} @ {fps:.2f} fps, {sample_s:.1f}s clip, {cpus} CPUs, "
        f"backend={backend}, hw_accel={hw_mode})"
    )

    table = Table(title="Benchmark Results", show_lines=False)
    table.add_column("profile", no_wrap=True)
    table.add_column("threads", justify="right")
    table.add_column("time (s)", justify="right")
    table.add_column("speed", justify="right")
    table.add_column("size (KiB)", justify="right")
    table.add_column("peak RAM (MiB)", justify="right")
    table.add_column("temp (°C)", justify="right")
    table.add_column("status")

    for m in measurements:
        speed = (m.clip_seconds / m.elapsed_seconds) if m.elapsed_seconds > 0 else 0.0
        size_kib = f"{m.size_bytes / 1024:.1f}" if m.success else "-"
        ram_str = f"{m.peak_ram_mb:.1f}" if m.peak_ram_mb > 0 else "-"
        temp_str = f"{m.temperature_c:.1f}" if m.temperature_c is not None else "-"
        status_str = "[green]ok[/green]" if m.success else "[red]failed[/red]"
        table.add_row(
            m.profile,
            str(m.threads),
            f"{m.elapsed_seconds:.2f}",
            f"{speed:.2f}x",
            size_kib,
            ram_str,
            temp_str,
            status_str,
        )
    console.print(table)
    console.print(
        f"\n[bold green]Recommended config:[/bold green] "
        f"output.profile={rec.profile}, performance.ffmpeg_threads={rec.ffmpeg_threads} "
        f"({rec.reason})"
    )


def run(
    input_path: Annotated[
        Path | None,
        typer.Option(
            "--input",
            "-i",
            help="Optional video file to benchmark; defaults to a synthetic 1080p30 clip.",
        ),
    ] = None,
    duration: Annotated[
        float,
        typer.Option(
            "--duration",
            "-d",
            help="Sample clip duration in seconds (1.0 to 30.0, default 5.0).",
        ),
    ] = 5.0,
    profiles: Annotated[
        str,
        typer.Option(
            "--profiles",
            "-p",
            help="Comma-separated profiles to test (default: fast,balanced,best).",
        ),
    ] = "fast,balanced,best",
    threads: Annotated[
        str,
        typer.Option(
            "--threads",
            "-t",
            help="Comma-separated FFmpeg thread counts to test (default: 1,2,3,4).",
        ),
    ] = "1,2,3,4",
    hw_accel: Annotated[
        str,
        typer.Option(
            "--hw-accel",
            help="Hardware acceleration mode: 'off', 'auto', or 'vaapi' (default: off).",
        ),
    ] = "off",
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Output benchmark measurements and recommendation as JSON.",
        ),
    ] = False,
) -> None:
    """Measure profiles and thread counts on this machine (FR-BEN-02)."""
    if duration < 1.0 or duration > 30.0:
        raise UsageError(
            what=f"invalid benchmark duration: {duration}",
            meaning="duration must be between 1.0 and 30.0 seconds",
            fix="use --duration between 1 and 30",
        )
    if hw_accel not in ("off", "auto", "vaapi"):
        raise UsageError(
            what=f"invalid hw-accel mode: '{hw_accel}'",
            meaning="hw-accel must be 'off', 'auto', or 'vaapi'",
            fix="use --hw-accel off|auto|vaapi",
        )

    parsed_profiles = _parse_profiles(profiles)
    parsed_threads = _parse_threads(threads)
    cfg = load_cli_config()

    vaapi_device = detect_vaapi_device() if hw_accel in ("auto", "vaapi") else None
    use_vaapi = vaapi_device is not None

    bench_root = ensure_private_dir(state_home() / "clipforge" / "benchmark")
    work_dir = Path(tempfile.mkdtemp(prefix="run-", dir=bench_root))
    try:
        sample_path = input_path or (work_dir / "synthetic_sample.mp4")
        if input_path is None:
            _generate_sample_clip(sample_path, duration)
        probe = _probe_sample(sample_path)
        measurements = _run_benchmark_suite(
            probe=probe,
            profiles=parsed_profiles,
            thread_counts=parsed_threads,
            clip_seconds=duration,
            work_dir=work_dir,
            use_vaapi=use_vaapi,
            vaapi_device=vaapi_device,
        )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    rec = recommend_performance_settings(measurements, max_ram_mb=cfg.performance.max_ram_mb)

    if json_output:
        v = probe.primary_video
        payload: dict[str, Any] = {
            "context": {
                "width": v.display_width if (v and v.display_width) else (v.width if v else 1920),
                "height": (
                    v.display_height if (v and v.display_height) else (v.height if v else 1080)
                ),
                "fps": float(v.avg_frame_rate) if (v and v.avg_frame_rate) else 30.0,
                "clip_seconds": measurements[0].clip_seconds if measurements else duration,
                "cpus": os.cpu_count() or 1,
                "hw_accel": hw_accel,
                "backend": "vp9_vaapi" if use_vaapi else "libvpx-vp9",
            },
            "results": [
                {
                    "profile": m.profile,
                    "threads": m.threads,
                    "clip_seconds": m.clip_seconds,
                    "elapsed_seconds": m.elapsed_seconds,
                    "size_bytes": m.size_bytes,
                    "peak_ram_mb": m.peak_ram_mb,
                    "temperature_c": m.temperature_c,
                    "success": m.success,
                }
                for m in measurements
            ],
            "recommendation": {
                "profile": rec.profile,
                "ffmpeg_threads": rec.ffmpeg_threads,
                "reason": rec.reason,
            },
        }
        typer.echo(json.dumps(payload, indent=2))
    else:
        _render_report(Console(), probe, measurements, rec, hw_accel, use_vaapi)

    if not any(m.success for m in measurements):
        raise typer.Exit(code=ExitCode.FATAL.value)
