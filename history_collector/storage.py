"""Crash-resistant CSV and metadata writing for raw historical extracts."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


RAW_EXTRACT_SCHEMA_VERSION = 2


class StorageError(OSError):
    pass


_WINDOWS_TRANSIENT_REPLACE_ERRORS = frozenset({5, 32, 33})
_REPLACE_RETRY_DELAYS_SECONDS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 1.0, 1.0)


def _replace_with_retry(source: Path, destination: Path) -> None:
    """Replace atomically, retrying short-lived Windows file locks."""
    for attempt in range(len(_REPLACE_RETRY_DELAYS_SECONDS) + 1):
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if (
                winerror not in _WINDOWS_TRANSIENT_REPLACE_ERRORS
                or attempt >= len(_REPLACE_RETRY_DELAYS_SECONDS)
            ):
                raise
            time.sleep(_REPLACE_RETRY_DELAYS_SECONDS[attempt])


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Durably stage and publish JSON; preserve the complete stage on final failure."""
    serialized = json.dumps(
        payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False
    ) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    preserve_temporary = False
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            _replace_with_retry(temporary, path)
        except OSError as exc:
            preserve_temporary = True
            raise StorageError(
                f"Could not publish JSON file {path}: {type(exc).__name__}: {exc}. "
                f"The complete staged JSON was preserved at {temporary}."
            ) from exc
        temporary = None
    finally:
        if temporary is not None and not preserve_temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()




def safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._-")
    return value[:120] or "panel"


def _atomic_write_text(path: Path, content: str, overwrite: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=str(path.parent),
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists() and not overwrite:
            raise FileExistsError(
                f"Raw history already exists and is immutable (overwrite disabled): {path}"
            )
        if overwrite:
            _replace_with_retry(tmp_path, path)
        else:
            # os.rename refuses to overwrite on the Windows runtime used by this project.
            os.rename(tmp_path, path)
        tmp_path = None
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)


def epoch_ms_to_datetime(timestamp_ms: int, tz: Any = timezone.utc) -> datetime:
    if isinstance(timestamp_ms, bool):
        raise ValueError("timestamp_ms must be an integer")
    try:
        number = Decimal(str(timestamp_ms))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("timestamp_ms must be an integer") from exc
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError("timestamp_ms must be a finite integer")
    return (_EPOCH_UTC + timedelta(milliseconds=int(number))).astimezone(tz)


def _timestamp_strings(timestamp_ms: int, tz: Any) -> tuple[str, str]:
    utc_dt = epoch_ms_to_datetime(timestamp_ms, timezone.utc)
    local_dt = utc_dt.astimezone(tz)
    return utc_dt.isoformat(timespec="milliseconds"), local_dt.isoformat(timespec="milliseconds")


def write_csv(
    output_path: Path,
    rows: list[dict[str, Any]],
    *,
    timezone_obj: Any,
    overwrite: bool = False,
) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=str(output_path.parent),
            prefix=f".{output_path.name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            writer = csv.DictWriter(
                handle,
                fieldnames=["timestamp_ms", "value", "timestamp_utc", "timestamp_local", "series_name"],
                extrasaction="ignore",
            )
            writer.writeheader()
            for row in rows:
                utc_text, local_text = _timestamp_strings(row["timestamp_ms"], timezone_obj)
                writer.writerow({
                    "timestamp_ms": int(row["timestamp_ms"]),
                    "value": row["value"],
                    "timestamp_utc": utc_text,
                    "timestamp_local": local_text,
                    "series_name": row.get("series_name", "value"),
                })
            handle.flush()
            os.fsync(handle.fileno())
        if output_path.exists() and not overwrite:
            raise FileExistsError(f"Output already exists and overwrite is disabled: {output_path}")
        if overwrite:
            _replace_with_retry(tmp_path, output_path)
        else:
            os.rename(tmp_path, output_path)
        tmp_path = None
        return file_sha256(output_path)
    except Exception as exc:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        if isinstance(exc, FileExistsError):
            raise
        raise StorageError(f"Failed to write CSV {output_path}: {exc}") from exc


def write_metadata(path: Path, metadata: dict[str, Any], overwrite: bool = False) -> None:
    text = json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    _atomic_write_text(path, text, overwrite=overwrite)


def make_output_paths(
    output_dir: Path,
    panel_file: str,
    start: datetime,
    end: datetime,
) -> tuple[Path, Path]:
    start_token = start.strftime("%Y%m%dT%H%M%S")
    end_token = end.strftime("%Y%m%dT%H%M%S")
    stem = f"{safe_name(Path(panel_file).stem)}__rawv{RAW_EXTRACT_SCHEMA_VERSION}__{start_token}__{end_token}"
    return output_dir / f"{stem}.csv", output_dir / f"{stem}.metadata.json"
