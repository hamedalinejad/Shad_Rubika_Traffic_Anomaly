"""Cross-platform process identity checks for runtime locks and heartbeats.

Windows PIDs are reusable. A liveness check must therefore compare the
process creation time with the timestamp written by the lock/heartbeat owner,
rather than treating any process with the same numeric PID as the owner.
"""
from __future__ import annotations

from datetime import datetime, timezone
import errno
import os
from typing import Any


_WINDOWS_EPOCH_OFFSET_SECONDS = 11_644_473_600
_WINDOWS_TICKS_PER_SECOND = 10_000_000


def _expected_epoch(value: Any) -> float | None:
    """Accept Unix epoch seconds or an ISO-8601 UTC timestamp."""
    if value is None or isinstance(value, bool):
        return None
    try:
        epoch = float(value)
    except (TypeError, ValueError, OverflowError):
        epoch = None
    if epoch is not None:
        return epoch if epoch > 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _windows_process_info(pid: int) -> tuple[bool, float | None]:
    """Return (alive, creation_time_unix_seconds) using native Win32 handles."""
    import ctypes
    from ctypes import wintypes

    if pid <= 0 or pid > 0xFFFFFFFF:
        return False, None

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
    )
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    process_synchronize = 0x00100000
    process_query_limited_information = 0x00001000
    wait_object_0 = 0x00000000
    wait_timeout = 0x00000102
    wait_failed = 0xFFFFFFFF
    error_access_denied = 5
    error_invalid_parameter = 87
    error_not_found = 1168

    handle = kernel32.OpenProcess(
        process_synchronize | process_query_limited_information,
        False,
        pid,
    )
    if not handle:
        error_code = ctypes.get_last_error()
        if error_code == error_access_denied:
            # The PID may belong to a protected process. Never delete its lock.
            return True, None
        if error_code in (error_invalid_parameter, error_not_found):
            return False, None
        raise OSError(error_code, ctypes.FormatError(error_code), f"pid={pid}")

    try:
        wait_result = kernel32.WaitForSingleObject(handle, 0)
        if wait_result == wait_object_0:
            return False, None
        if wait_result == wait_failed:
            error_code = ctypes.get_last_error()
            raise OSError(error_code, ctypes.FormatError(error_code), f"pid={pid}")
        if wait_result != wait_timeout:
            # Unknown status: fail closed and preserve the lock.
            return True, None

        created = FILETIME()
        exited = FILETIME()
        kernel = FILETIME()
        user = FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            error_code = ctypes.get_last_error()
            raise OSError(error_code, ctypes.FormatError(error_code), f"pid={pid}")

        ticks = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
        if ticks <= 0:
            return True, None
        created_epoch = ticks / _WINDOWS_TICKS_PER_SECOND - _WINDOWS_EPOCH_OFFSET_SECONDS
        return True, created_epoch
    finally:
        kernel32.CloseHandle(handle)


def is_process_alive(
    pid: object,
    *,
    expected_started_at: Any = None,
    reuse_tolerance_seconds: float = 0.25,
) -> bool:
    """Check whether PID is alive and still belongs to the lock/heartbeat owner.

    Unknown access/errors are treated conservatively as alive. If a process with
    the same PID was created after the owner's start timestamp, the original
    owner has exited and Windows has recycled its PID; the lock is stale.
    """
    if isinstance(pid, bool):
        return False
    try:
        value = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if value <= 0:
        return False

    expected_epoch = _expected_epoch(expected_started_at)

    if os.name == "nt":
        try:
            alive, actual_epoch = _windows_process_info(value)
        except (OSError, SystemError):
            return True
        if not alive:
            return False
        if expected_epoch is not None and actual_epoch is not None:
            try:
                tolerance = max(0.0, float(reuse_tolerance_seconds))
            except (TypeError, ValueError, OverflowError):
                tolerance = 1.5
            if actual_epoch > expected_epoch + tolerance:
                return False
        return True

    try:
        os.kill(value, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OverflowError:
        return False
    except SystemError:
        # Conservative fallback for non-standard/embedded Python runtimes.
        return True
    except OSError as exc:
        return exc.errno != errno.ESRCH
