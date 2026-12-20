"""Bound launchd diagnostics without redirecting interactive CLI output."""
from contextlib import contextmanager
import logging
import os
from logging.handlers import RotatingFileHandler
import time
from typing import Iterator, TextIO


class ServiceLog(RotatingFileHandler):
    def __init__(self, path: str, max_bytes: int = 1024**2, backups: int = 3) -> None:
        super().__init__(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8", delay=True)
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.last = None
        self.since = 0.0
        self.repeated = 0

    def _open(self) -> TextIO:
        return open(self.baseFilename, self.mode, encoding=self.encoding,
                    opener=lambda path, flags: os.open(path, flags, 0o600))

    def handleError(self, record: logging.LogRecord) -> None:
        # Never fall back to an unbounded traceback or break sampling on ENOSPC.
        pass

    def emit(self, record: logging.LogRecord) -> None:
        now = time.monotonic()
        # Only fixed messages and exception types reach this logger.
        key = record.getMessage().split("; retrying", 1)[0]
        if key == self.last and now - self.since < 60:
            self.repeated += 1
            return
        if self.repeated:
            super().emit(logging.makeLogRecord({"msg": f"previous message repeated {self.repeated} times"}))
        self.last, self.since, self.repeated = key, now, 0
        super().emit(record)


@contextmanager
def service_log(path: str) -> Iterator[logging.Logger]:
    log = logging.getLogger("clash_verge_monitor")
    handler = ServiceLog(path)
    old_level, propagate = log.level, log.propagate
    log.setLevel(logging.INFO)
    log.propagate = False
    log.addHandler(handler)
    try:
        yield log
    finally:
        log.removeHandler(handler)
        handler.close()
        log.setLevel(old_level)
        log.propagate = propagate
