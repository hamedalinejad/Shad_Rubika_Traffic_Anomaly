import json, os, tempfile, time
from pathlib import Path
from typing import Any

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
                (winerror not in _WINDOWS_TRANSIENT_REPLACE_ERRORS and not isinstance(exc, PermissionError))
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


