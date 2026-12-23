"""Rotating application, error, and per-job loggers (FR-LOG-01, FR-LOG-02, FR-SEC-04)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path

from clipforge.utils.paths import ensure_private_dir, open_private_file

_LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
_APP_MAX_BYTES = 5 * 1024 * 1024
_JOB_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 3
_DB_STDERR_MAX_BYTES = 2048


class _PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self) -> TextIOWrapper:
        return open(
            self.baseFilename,
            "a",
            encoding=self.encoding,
            errors=self.errors,
            opener=open_private_file,
        )


def escape_controls(text: str) -> str:
    """Render media diagnostics as text, including when a filename contains a newline."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", lambda match: ascii(match[0])[1:-1], text)


class _OneLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return escape_controls(super().format(record))


def bound_stderr_tail(stderr: str, max_bytes: int = _DB_STDERR_MAX_BYTES) -> str:
    """Truncate stderr to at most ``max_bytes`` UTF-8 bytes from the tail (RULE-18)."""
    if not stderr:
        return ""
    encoded = stderr.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return stderr
    return encoded[-max_bytes:].decode("utf-8", errors="ignore")


def configure_job_logger(log_dir: Path, job_id: int) -> tuple[logging.Logger, Callable[[], None]]:
    """Create a per-job logger writing to application.log, errors.log, and jobs/job_<id>.log."""
    ensure_private_dir(log_dir)
    jobs_dir = ensure_private_dir(log_dir / "jobs")

    app_log = log_dir / "application.log"
    err_log = log_dir / "errors.log"
    job_log = jobs_dir / f"job_{job_id:04d}.log"

    logger = logging.getLogger(f"clipforge.job.{job_id}.{id(log_dir)}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    formatter = _OneLineFormatter(_LOG_FORMAT)

    def _close() -> None:
        for h in list(logger.handlers):
            h.flush()
            logger.removeHandler(h)
            h.close()

    try:
        for path, max_bytes, backups, level in (
            (app_log, _APP_MAX_BYTES, _BACKUP_COUNT, logging.INFO),
            (err_log, _APP_MAX_BYTES, _BACKUP_COUNT, logging.ERROR),
            (job_log, _JOB_MAX_BYTES, 2, logging.DEBUG),
        ):
            handler = _PrivateRotatingFileHandler(
                path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8"
            )
            handler.setLevel(level)
            handler.setFormatter(formatter)
            logger.addHandler(handler)
    except BaseException:
        _close()
        raise

    return logger, _close
