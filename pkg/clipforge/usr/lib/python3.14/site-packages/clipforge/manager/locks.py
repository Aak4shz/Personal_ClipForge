"""File locks and duplicate-detection (Phase 9, FR-RES-05, FR-RES-06, RULE-26).

One ``flock`` per output folder makes a second process on the same job fail
fast instead of racing on the database. Duplicate detection compares input
fingerprint + output folder + config snapshot and prompts resume / new /
cancel.
"""

from __future__ import annotations

import fcntl
import os
import stat
import threading
from pathlib import Path
from types import TracebackType

from clipforge.core.errors import UsageError

_held = threading.local()


class JobLock:
    """Exclusive lock on an output folder, held for the life of a job run.

    Acquire with ``with JobLock(output_dir) as lock:``. A second process
    trying the same folder fails immediately if the job is still active.
    """

    def __init__(self, output_dir: Path, *, reentrant: bool = False) -> None:
        self.output_dir = output_dir.resolve()
        self.lock_path = self.output_dir / ".clipforge.lock"
        self.reentrant = reentrant
        self._fd: int | None = None

    def __enter__(self) -> JobLock:
        if getattr(_held, "pid", None) != os.getpid():
            _held.pid = os.getpid()
            _held.paths = set()
        if self.reentrant and self.lock_path in _held.paths:
            return self
        self.output_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._fd = os.open(
                self.lock_path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
            )
        except OSError as exc:
            raise JobLockedError(
                f"cannot open lock in {self.output_dir}",
                meaning=str(exc),
                fix="choose an output folder with a regular lock file",
            ) from exc
        try:
            if not stat.S_ISREG(os.fstat(self._fd).st_mode):
                raise JobLockedError(
                    f"invalid lock file in {self.output_dir}",
                    fix="choose an output folder with a regular lock file",
                )
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self._fd)
            self._fd = None
            raise JobLockedError(
                f"job already running on {self.output_dir}",
                meaning="another clipforge process holds the lock for this output folder",
                fix="wait for that run to finish, then run again",
            ) from None
        except BaseException:
            os.close(self._fd)
            self._fd = None
            raise
        _held.paths.add(self.lock_path)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                _held.paths.discard(self.lock_path)
                os.close(self._fd)
                self._fd = None


class JobLockedError(UsageError):
    """Raised when a second process tries to run on a locked output folder."""

    def __init__(self, message: str, meaning: str = "", fix: str = "") -> None:
        super().__init__(what=message, meaning=meaning, fix=fix)


def duplicate_detected(db_path: Path, input_path: Path, output_dir: Path) -> tuple[int, str] | None:
    """Return (job_id, state) for an existing job on the same input+output, or None.

    Used by the resume command to decide between resume, new, and cancel.
    The fingerprint itself (input bytes) is compared by the caller.
    """
    from clipforge.storage.repo import job_exists

    return job_exists(db_path, input_path, output_dir)
