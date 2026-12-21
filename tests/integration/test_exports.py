"""Real media and UI checks for saved-clip exports."""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from textual.widgets import Button, Input, SelectionList

from clipforge.encoding.exports import (
    convert,
    export_batch,
    load_clips,
    read_results,
    run_command,
    validate_animation,
    validate_range,
)
from clipforge.storage.manifest import write_manifest
from clipforge.tui.app import ClipForgeTUI
from clipforge.tui.exports import ClipExports
from clipforge.utils.hashing import sha256_file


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
    export_batch(saved, [request(), request("sticker")], stop, lambda _: None)
    records = read_results(saved)
    assert records["1:gif"]["state"] == "stopped"
    assert records["1:sticker"]["state"] == "pending"
    export_batch(saved, list(records.values()), threading.Event(), lambda _: None)
    assert all(r["state"] == "complete" for r in read_results(saved).values())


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
    async def check() -> None:
        app = ClipForgeTUI()
        async with app.run_test(size=(120, 55)) as pilot:
            app.query_one("#output", Input).value = str(saved)
            app._handle_command("exports")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ClipExports)
            try:
                await screen.workers.wait_for_complete()
                screen.query_one(SelectionList).select(1)
                await pilot.pause()
                screen.query_one("#export-mode", Button).press()
                await pilot.pause()
                assert screen.mode == "sticker"
                screen.query_one("#export-mode", Button).press()
                await pilot.pause()
                assert screen.mode == "both"
                assert len(screen.requests()) == 2
                screen.query_one("#export-run", Button).press()
                await pilot.pause()
                assert screen.pending is not None
                screen.query_one("#export-run", Button).press()
                await pilot.pause()
                await screen.workers.wait_for_complete()
                assert all(r["state"] == "complete" for r in read_results(saved).values())

            finally:
                screen.dismiss(None)
                await pilot.pause()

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
