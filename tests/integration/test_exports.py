"""Real media and UI checks for saved-clip exports."""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from textual.widgets import Input, RichLog, SelectionList, Static

from clipforge.encoding.exports import (
    convert,
    export_batch,
    gif_size_limit,
    load_clips,
    read_results,
    run_command,
    validate_animation,
    validate_range,
)
from clipforge.storage.manifest import write_manifest
from clipforge.tui.app import ClipForgeTUI
from clipforge.tui.exports import ClipExports
from clipforge.utils.hashing import fingerprint, sha256_file


def make_saved(folder: Path, size: str, seconds: int) -> Path:
    clip = folder / "clip_0001.webm"
    run_command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={size}:rate=15",
            "-t",
            str(seconds),
            "-c:v",
            "libvpx-vp9",
            str(clip),
        ],
        threading.Event(),
    )
    write_manifest(
        folder,
        1,
        [
            dict(
                index=1,
                state="COMPLETED",
                start_us=0,
                duration_us=seconds * 1_000_000,
                path=str(clip),
                sha256=sha256_file(clip),
            )
        ],
    )
    return folder


@pytest.fixture
def saved(tmp_path: Path) -> Path:
    return make_saved(tmp_path, "160x90", 1)


def request(kind: str = "gif") -> dict[str, Any]:
    return dict(index=1, kind=kind, start=0, end=1, width=160, policy="replace")


def record_original(folder: Path, source: Path, start_us: int = 0) -> None:
    clip = folder / "clip_0001.webm"
    write_manifest(
        folder,
        1,
        [
            dict(
                index=1,
                state="COMPLETED",
                start_us=start_us,
                duration_us=1_000_000,
                path=str(clip),
                sha256=sha256_file(clip),
            )
        ],
        input_path=str(source),
        config_snapshot={"input_fingerprint": fingerprint(source)},
    )


def test_real_both(saved: Path) -> None:
    original = (saved / "clip_0001.webm").read_bytes()
    export_batch(saved, [request(), request("sticker")], threading.Event(), lambda _: None)
    records = read_results(saved)
    assert all(r["state"] == "complete" for r in records.values()), records
    assert (saved / "clip_0001.webm").read_bytes() == original
    with Image.open(saved / "stickers/clip_0001.webp") as image:
        image.load()
        assert image.size == (512, 512)
        assert image.convert("RGBA").getchannel("A").getextrema() == (0, 255)
    assert records["1:sticker"]["size_bytes"] <= 512000


def test_trimmed_portrait_sticker(tmp_path: Path) -> None:
    make_saved(tmp_path, "90x160", 11)
    record = convert(
        tmp_path,
        dict(request("sticker"), start=0.5, end=10.5),
        threading.Event(),
    )
    assert 9.75 <= record["duration"] <= 10
    with Image.open(record["path"]) as image:
        alpha = image.convert("RGBA").getchannel("A")
        assert alpha.getpixel((0, 256)) == 0
        assert alpha.getpixel((256, 0)) == 255


def test_changed_clip_and_failed_replacement(saved: Path) -> None:
    convert(saved, request(), threading.Event())
    target = saved / "gifs/clip_0001.gif"
    original = target.read_bytes()
    (saved / "clip_0001.webm").write_bytes(b"changed")
    assert load_clips(saved)[0]["availability"] != "Available"
    export_batch(saved, [request()], threading.Event(), lambda _: None)
    assert read_results(saved)["1:gif"]["state"] == "failed"
    assert target.read_bytes() == original


def test_stop_preserves_retry_queue(saved: Path) -> None:
    stop = threading.Event()
    stop.set()
    export_batch(saved, [dict(request(), gif_max_mib=2), request("sticker")], stop, lambda _: None)
    records = read_results(saved)
    assert records["1:gif"]["state"] == "stopped"
    assert records["1:gif"]["gif_max_mib"] == 2
    assert records["1:sticker"]["state"] == "pending"
    export_batch(saved, list(records.values()), threading.Event(), lambda _: None)
    results = read_results(saved)
    assert all(r["state"] == "complete" for r in results.values())
    assert results["1:gif"]["gif_max_mib"] == 2


@pytest.mark.parametrize(
    "start,end,kind", [(0, 11, "sticker"), (-1, 1, "gif"), (0, float("nan"), "gif")]
)
def test_ranges(start: float, end: float, kind: str) -> None:
    with pytest.raises(ValueError):
        validate_range(20, start, end, kind)


def test_invalid_sticker(tmp_path: Path) -> None:
    path = tmp_path / "bad.webp"
    Image.new("RGB", (512, 512)).save(path)
    with pytest.raises(ValueError):
        validate_animation(path, "sticker", 1)


def test_symlink_output(saved: Path, tmp_path: Path) -> None:
    (saved / "gifs").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="symlink"):
        convert(saved, request(), threading.Event())


def test_tui_controls(saved: Path) -> None:
    original = saved / "original source.webm"
    original.write_bytes((saved / "clip_0001.webm").read_bytes())
    record_original(saved, original)
    convert(saved, request(), threading.Event())

    async def check() -> None:
        app = ClipForgeTUI()
        async with app.run_test(size=(120, 55)) as pilot:
            app.query_one("#output", Input).value = str(saved)
            await pilot.click("#exports")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ClipExports)
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=15)
            screen.query_one(SelectionList).select(1)
            await pilot.click("#export-mode")
            assert screen.mode == "sticker"
            await pilot.pause(0.25)
            await pilot.click("#export-mode")
            assert screen.mode == "both"
            await pilot.click("#export-source")
            await pilot.click("#export-policy")
            await pilot.pause(0.25)
            await pilot.click("#export-policy")
            screen.query_one("#export-floor", Input).value = "90"
            gif_limit = screen.query_one("#export-gif-mib", Input)
            assert gif_limit.value == "8"
            gif_limit.scroll_visible(animate=False, immediate=True)
            await pilot.pause()
            assert await pilot.click("#export-gif-mib")
            await pilot.press("end", "backspace", "4")
            assert gif_limit.value == "4"
            screen.query_one("#export-run").scroll_visible(animate=False, immediate=True)
            await pilot.pause()
            await pilot.click("#export-run")
            assert screen.pending is not None
            assert str(original) in str(screen.query_one("#export-status", Static).content)
            await pilot.pause(0.25)
            await pilot.click("#export-run")
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=25)
            records = read_results(saved)
            assert all(r["state"] == "complete" for r in records.values())
            assert all(r["source_mode"] == "original" for r in records.values())
            assert Path(records["1:gif"]["path"]).name == "clip_0001_1.gif"
            assert records["1:sticker"]["quality"] == 90
            assert records["1:gif"]["gif_max_mib"] == 4
            assert "gif_max_mib" not in records["1:sticker"]
            assert records["1:sticker"]["size_bytes"] <= 512_000
            log = "\n".join(line.text for line in screen.query_one(RichLog).lines)
            assert "Original (HQ)" in log
            assert "GIF attempt 1/" in log
            assert "15.00 FPS" in log
            await pilot.press("escape")

    asyncio.run(check())


def test_partial_success_and_retry(saved: Path) -> None:
    blocked = saved / "stickers"
    blocked.touch()
    export_batch(saved, [request(), request("sticker")], threading.Event(), lambda _: None)
    records = read_results(saved)
    assert records["1:gif"]["state"] == "complete"
    assert records["1:sticker"]["state"] == "failed"
    gif = saved / "gifs/clip_0001.gif"
    before = gif.stat().st_ino
    blocked.unlink()
    retry = [record for record in records.values() if record["state"] != "complete"]
    export_batch(saved, retry, threading.Event(), lambda _: None)
    assert read_results(saved)["1:sticker"]["state"] == "complete"
    assert gif.stat().st_ino == before


def test_copy_and_keep(saved: Path) -> None:
    convert(saved, request(), threading.Event())
    kept = convert(saved, dict(request(), policy="keep"), threading.Event())
    assert kept["kept"] is True
    copied = convert(saved, dict(request(), policy="copy"), threading.Event())
    assert Path(copied["path"]).name == "clip_0001_1.gif"


def test_bad_history(saved: Path) -> None:
    (saved / "exports.json").write_text('{"bad": {}}')
    with pytest.raises(ValueError, match="Invalid export history record"):
        read_results(saved)


def test_running_process_stops() -> None:
    import sys

    from clipforge.encoding.exports import ExportStopped

    stop = threading.Event()
    timer = threading.Timer(0.2, stop.set)
    timer.start()
    try:
        with pytest.raises(ExportStopped):
            run_command([sys.executable, "-c", "import time; time.sleep(60)"], stop)
    finally:
        timer.cancel()


def test_oversize_sticker(tmp_path: Path) -> None:
    path = tmp_path / "oversize.webp"
    path.write_bytes(b"0" * 512001)
    with pytest.raises(ValueError, match="500 KB"):
        validate_animation(path, "sticker", 1)


def test_gif_high_quality_does_not_upscale(saved: Path) -> None:
    export = request()
    del export["width"]
    record = convert(saved, export, threading.Event())
    with Image.open(record["path"]) as image:
        assert image.size == (160, 90)
    assert record["fps"] == 15


def test_short_sticker_quality_floor(saved: Path) -> None:
    record = convert(saved, dict(request("sticker"), quality_floor=90), threading.Event())
    assert record["quality"] == 90
    assert record["size_bytes"] <= 512000
    assert (record["width_px"], record["height_px"]) == (512, 512)


def test_original_source_hq_and_changed_rejected(saved: Path) -> None:
    source = saved / "original source.webm"
    run_command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:size=640x360:rate=30:duration=1",
            "-f",
            "lavfi",
            "-i",
            "color=blue:size=640x360:rate=30:duration=1",
            "-f",
            "lavfi",
            "-i",
            "color=green:size=640x360:rate=30:duration=1",
            "-filter_complex",
            "[0:v][1:v][2:v]concat=n=3:v=1:a=0,"
            "drawbox=x=20:y=20:w=40:h=40:color=white:t=fill:enable='lt(mod(t,0.2),0.1)'",
            "-c:v",
            "libvpx-vp9",
            "-deadline",
            "realtime",
            "-cpu-used",
            "6",
            str(source),
        ],
        threading.Event(),
    )
    record_original(saved, source, start_us=1_200_000)
    export = dict(request(), start=0.2, end=0.8, width=960, source_mode="original")
    result = convert(saved, export, threading.Event())
    assert result["source_mode"] == "original"
    assert (result["width_px"], result["height_px"]) == (640, 360)
    assert result["duration"] == pytest.approx(0.6, abs=0.01)
    assert result["fps"] == pytest.approx(20)
    with Image.open(result["path"]) as image:
        for frame in range(result["frames"]):
            image.seek(frame)
            pixel = image.convert("RGB").getpixel((300, 200))
            assert isinstance(pixel, tuple)
            r, g, b = pixel
            assert b > 200 and r < 40 and g < 40
    original_result = Path(result["path"]).read_bytes()
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        convert(saved, export, threading.Event())
    assert Path(result["path"]).read_bytes() == original_result
    source.unlink()
    with pytest.raises(ValueError, match="missing"):
        convert(saved, export, threading.Event())


def test_original_missing_identity_fails_without_fallback(saved: Path) -> None:
    with pytest.raises(ValueError, match="identity"):
        convert(saved, dict(request(), source_mode="original"), threading.Event())


def test_corrupted_original_is_not_published(saved: Path) -> None:
    source = saved / "corrupt.mp4"
    source.write_bytes(b"corrupted media")
    record_original(saved, source)
    export_batch(saved, [dict(request(), source_mode="original")], threading.Event(), print)
    assert read_results(saved)["1:gif"]["state"] == "failed"
    assert not (saved / "gifs/clip_0001.gif").exists()


@pytest.mark.parametrize("mode", ["saved", "original"])
def test_replace_cannot_overwrite_the_recorded_original(saved: Path, mode: str) -> None:
    source = saved / "gifs/clip_0001.gif"
    source.parent.mkdir()
    actual_media = (saved / "clip_0001.webm").read_bytes()
    source.write_bytes(actual_media)
    record_original(saved, source)

    with pytest.raises(ValueError, match="destination is the original"):
        convert(saved, dict(request(), source_mode=mode), threading.Event())
    assert source.read_bytes() == actual_media


def test_original_rotation_and_sample_aspect_ratio(saved: Path) -> None:
    wide = saved / "wide pixels.mp4"
    source = saved / "rotated original.mp4"
    stop = threading.Event()
    run_command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(saved / "clip_0001.webm"),
            "-vf",
            "setsar=2",
            "-c:v",
            "libx264",
            str(wide),
        ],
        stop,
    )
    run_command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-display_rotation:v:0",
            "90",
            "-i",
            str(wide),
            "-c",
            "copy",
            str(source),
        ],
        stop,
    )
    record_original(saved, source)

    gif = convert(saved, dict(request(), source_mode="original"), stop)
    assert (gif["width_px"], gif["height_px"]) == (45, 160)
    sticker = convert(saved, dict(request("sticker"), source_mode="original"), stop)
    with Image.open(sticker["path"]) as image:
        alpha = image.convert("RGBA").getchannel("A")
        assert alpha.getbbox() == (184, 0, 328, 512)


def test_sticker_rejects_oversize_at_requested_quality(saved: Path) -> None:
    source = saved / "noisy.mp4"
    run_command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-filter_threads",
            "1",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=512x512:rate=15:duration=1,noise=alls=70:allf=t+u",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "ultrafast",
            "-crf",
            "0",
            str(source),
        ],
        threading.Event(),
    )
    record_original(saved, source)
    with pytest.raises(ValueError, match=r"quality 90 or higher.*shorter range"):
        convert(
            saved,
            dict(request("sticker"), source_mode="original", quality_floor=90),
            threading.Event(),
        )
    assert not (saved / "stickers/clip_0001.webp").exists()


def test_gif_size_limit_validation() -> None:
    assert gif_size_limit(8) == 8 * 1024 * 1024
    assert gif_size_limit(0) == 256 * 1024 * 1024
    for invalid in (-1, 257, "8", True, 8.5):
        with pytest.raises(ValueError, match="size"):
            gif_size_limit(invalid)


def test_gif_balanced_retry_keeps_duration_and_original(tmp_path: Path) -> None:
    make_saved(tmp_path, "160x90", 2)
    source = tmp_path / "motion source.mp4"
    run_command(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=960x540:rate=30,noise=alls=8:allf=t+u",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-threads",
            "2",
            str(source),
        ],
        threading.Event(),
    )
    clip = tmp_path / "clip_0001.webm"
    write_manifest(
        tmp_path,
        1,
        [
            dict(
                index=1,
                state="COMPLETED",
                start_us=0,
                duration_us=2_000_000,
                path=str(clip),
                sha256=sha256_file(clip),
            )
        ],
        input_path=str(source),
        config_snapshot={"input_fingerprint": fingerprint(source)},
    )
    req = dict(request(), width=960, end=2, source_mode="original", source_path=str(source))
    big = convert(tmp_path, dict(req, gif_max_mib=0), threading.Event())
    assert big["size_bytes"] > 1024 * 1024
    old_hash = sha256_file(Path(big["path"]))
    with pytest.raises(ValueError, match="Choose Copy or Replace"):
        convert(tmp_path, dict(req, gif_max_mib=1, policy="keep"), threading.Event())
    messages: list[str] = []
    result = convert(
        tmp_path,
        dict(req, gif_max_mib=1, policy="copy"),
        threading.Event(),
        report=messages.append,
    )
    assert result["size_bytes"] <= 1024 * 1024
    assert result["duration"] == 2
    assert result["gif_max_mib"] == 1
    assert result["width_px"] <= 960 and result["fps"] <= 20
    assert any("optimizing next attempt" in m for m in messages)
    assert sha256_file(Path(big["path"])) == old_hash
    assert sha256_file(clip) == load_clips(tmp_path)[0]["sha256"]
