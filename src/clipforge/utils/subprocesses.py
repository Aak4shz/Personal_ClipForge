"""Bounded capture for short-lived media probes and verification subprocesses."""

from __future__ import annotations

import os
import selectors
import subprocess
import threading
import time
from contextlib import suppress

import psutil  # type: ignore[import-untyped]

from clipforge.core.constants import MIB


class CommandOutputLimit(OSError):
    """A child produced more diagnostic or metadata output than allowed."""


class CommandStopped(Exception):
    """The caller cancelled the operation."""


def run_bounded(
    args: list[str],
    *,
    timeout: float,
    stop: threading.Event | None = None,
    stdout_limit: int = 8 * 1024 * 1024,
    stderr_limit: int = 128 * 1024,
    max_ram_mb: int = 1500,
) -> subprocess.CompletedProcess[bytes]:
    """Read both pipes in bounded chunks and always reap the child."""
    if stop is not None and stop.is_set():
        raise CommandStopped()
    deadline = time.monotonic() + timeout
    stdout = bytearray()
    stderr = bytearray()
    with (
        subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as process,
        selectors.DefaultSelector() as selector,
    ):
        assert process.stdout is not None and process.stderr is not None
        selector.register(process.stdout, selectors.EVENT_READ, (stdout, stdout_limit))
        selector.register(process.stderr, selectors.EVENT_READ, (stderr, stderr_limit))
        try:
            while True:
                if stop is not None and stop.is_set():
                    raise CommandStopped()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                with suppress(psutil.Error):
                    if psutil.Process(process.pid).memory_info().rss > max_ram_mb * MIB:
                        raise OSError(f"{args[0]} memory limit exceeded ({max_ram_mb} MiB)")
                if not selector.get_map():
                    if process.poll() is not None:
                        break
                    time.sleep(min(remaining, 0.1))
                    continue
                for key, _ in selector.select(min(remaining, 0.1)):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fd)
                        continue
                    buffer, limit = key.data
                    if len(buffer) + len(chunk) > limit:
                        raise CommandOutputLimit(f"{args[0]} exceeded its captured output limit")
                    buffer.extend(chunk)
        except BaseException:
            with suppress(ProcessLookupError):
                process.kill()
            raise
    return subprocess.CompletedProcess(args, process.returncode, bytes(stdout), bytes(stderr))
