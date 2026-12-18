import glob
import json
import logging
import logging.handlers
import os
import re
from datetime import datetime, timedelta
from typing import Optional


_DATE_RE = re.compile(r"-(\d{4}-\d{2}-\d{2})(?=\.[^.]+$)")


def dated_log_path(base_path: str, day: Optional[str] = None) -> str:
    """Map a base log path to its dated form for a given day (today if None).

    e.g.  '/logs/customer_fetch.log'  ->  '/logs/customer_fetch-2026-12-03.log'
    """
    if day is None:
        day = datetime.now().strftime('%Y-%m-%d')
    root, ext = os.path.splitext(base_path)
    return f"{root}-{day}{ext}"


def _retention_days(default: int = 15) -> int:
    try:
        v = int(os.getenv('LOG_RETENTION_DAYS', '').strip() or default)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def cleanup_old_dated_logs(log_dir, retention_days: Optional[int] = None) -> None:
    """Delete dated log files (``*-YYYY-MM-DD.<ext>``) older than retention_days.

    Only touches files matching the dated pattern, so plain/undated files are left
    alone. Robust to unparseable names.
    """
    try:
        days = retention_days if retention_days is not None else _retention_days()
        cutoff = (datetime.now() - timedelta(days=days)).date()
        for path in glob.glob(os.path.join(str(log_dir), '*-*.log')) + \
                glob.glob(os.path.join(str(log_dir), '*-*.log.*')):
            m = _DATE_RE.search(os.path.basename(path))
            if not m:
                continue
            try:
                file_day = datetime.strptime(m.group(1), '%Y-%m-%d').date()
            except ValueError:
                continue
            if file_day < cutoff:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except Exception:
        pass


class DatedDailyFileHandler(logging.FileHandler):
    """A file handler that writes to a per-day dated file (``<stem>-YYYY-MM-DD.log``)
    and rolls over to a new dated file when the calendar date changes. On each
    rollover it prunes dated files older than the retention window. Handles both
    running across midnight and process restarts (the active file is always today's).
    """

    def __init__(self, base_path, retention_days: Optional[int] = None, encoding='utf-8'):
        self._base_path = str(base_path)
        self._retention_days = retention_days if retention_days is not None else _retention_days()
        self._current_day = datetime.now().strftime('%Y-%m-%d')
        os.makedirs(os.path.dirname(self._base_path), exist_ok=True)
        super().__init__(dated_log_path(self._base_path, self._current_day),
                         encoding=encoding, delay=True)
        cleanup_old_dated_logs(os.path.dirname(self._base_path), self._retention_days)

    def emit(self, record):
        today = datetime.now().strftime('%Y-%m-%d')
        if today != self._current_day:
            self._current_day = today
            try:
                self.close()
            except Exception:
                pass
            self.baseFilename = os.path.abspath(dated_log_path(self._base_path, today))
            self.stream = None  # reopened lazily by FileHandler.emit
            cleanup_old_dated_logs(os.path.dirname(self._base_path), self._retention_days)
        super().emit(record)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "time": self.formatTime(record, self.datefmt),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True)


def setup_logging(level: str = "INFO", json_output: bool = False, file_path: str = None) -> None:
    handlers = [logging.StreamHandler()]
    if file_path:
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        file_handler = DatedDailyFileHandler(file_path, encoding="utf-8")
        handlers.append(file_handler)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level.upper())
    for handler in handlers:
        if json_output:
            handler.setFormatter(JsonFormatter())
        else:
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root.addHandler(handler)
