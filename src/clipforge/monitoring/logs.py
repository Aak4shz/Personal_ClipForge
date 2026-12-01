"""Rotating application, error, and per-job loggers (FR-LOG-01, FR-LOG-02, FR-SEC-04)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from clipforge.utils.paths import ensure_private_dir, ensure_private_file

_LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
_APP_MAX_BYTES = 5 * 1024 * 1024
_JOB_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 3
_DB_STDERR_MAX_BYTES = 2048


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

    formatter = logging.Formatter(_LOG_FORMAT)

    app_handler = RotatingFileHandler(
        app_log, maxBytes=_APP_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8"
    )
    app_handler.setLevel(logging.INFO)
    app_handler.setFormatter(formatter)

    err_handler = RotatingFileHandler(
        err_log, maxBytes=_APP_MAX_BYTES, backupCount=_BACKUP_COUNT, encoding="utf-8"
    )
    err_handler.setLevel(logging.ERROR)
    err_handler.setFormatter(formatter)

    job_handler = RotatingFileHandler(
        job_log, maxBytes=_JOB_MAX_BYTES, backupCount=2, encoding="utf-8"
    )
    job_handler.setLevel(logging.DEBUG)
    job_handler.setFormatter(formatter)

    logger.addHandler(app_handler)
    logger.addHandler(err_handler)
    logger.addHandler(job_handler)

    for log_path in (app_log, err_log, job_log):
        ensure_private_file(log_path)

    def _close() -> None:
        for h in list(logger.handlers):
            h.flush()
            logger.removeHandler(h)
            h.close()
        for log_path in (app_log, err_log, job_log):
            ensure_private_file(log_path)

    return logger, _close
