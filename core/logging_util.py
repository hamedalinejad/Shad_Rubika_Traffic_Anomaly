"""Lightweight Core logging with optional structured JSON for SIEM ingestion."""

from __future__ import annotations

import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from datetime import datetime, timezone

_CONFIGURED = False


class JsonLogFormatter(logging.Formatter):
    """Emit one UTC JSON object per record and retain explicit extra fields."""

    _standard = set(logging.makeLogRecord({}).__dict__)

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds")
        if timestamp.endswith("+00:00"):
            timestamp = timestamp[:-6] + "Z"
        payload = {
            "timestamp_utc": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key not in self._standard and not key.startswith("_"):
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def get_logger(name: str = "core") -> logging.Logger:
    global _CONFIGURED
    logger = logging.getLogger(name)
    if not _CONFIGURED:
        handler = logging.StreamHandler(sys.stdout)
        if os.environ.get("CORE_LOG_FORMAT", "plain").strip().lower() == "json":
            handler.setFormatter(JsonLogFormatter())
        else:
            handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
        root = logging.getLogger("core")
        if not root.handlers:
            root.addHandler(handler)
        root.setLevel(os.environ.get("CORE_LOG_LEVEL", "INFO").upper())
        # Keep Core diagnostics after the console window/process exits.
        log_path = Path(__file__).resolve().parents[1] / "data" / "logs" / "core.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            resolved_log_path = os.path.normcase(os.path.abspath(str(log_path)))
            already_attached = any(
                isinstance(existing, RotatingFileHandler)
                and os.path.normcase(os.path.abspath(existing.baseFilename)) == resolved_log_path
                for existing in root.handlers
            )
            if not already_attached:
                file_handler = RotatingFileHandler(
                    str(log_path), maxBytes=5 * 1024 * 1024, backupCount=5,
                    encoding="utf-8", delay=True,
                )
                if os.environ.get("CORE_LOG_FORMAT", "plain").strip().lower() == "json":
                    file_handler.setFormatter(JsonLogFormatter())
                else:
                    file_handler.setFormatter(
                        logging.Formatter(
                            "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S",
                        )
                    )
                root.addHandler(file_handler)
        except OSError:
            # File logging is best-effort; a read-only deployment still runs on console.
            pass
        _CONFIGURED = True
    return logger
