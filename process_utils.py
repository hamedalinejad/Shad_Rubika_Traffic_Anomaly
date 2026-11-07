"""Cross-platform process liveness checks for runtime locks and heartbeats.

On Windows, use the native process handle API instead of os.kill(pid, 0).
The latter is unreliable in some embedded/portable Python environments and
can raise a CPython SystemError rather than an ordinary OSError.
"""
from __future__ import annotations

import errno
import os


def _windows_process_is_alive(pid: int) -> bool:
    """Return whether a Windows process exists, without sending it a signal."""
    import ctypes
    from ctypes import wintypes

    if pid <= 0 or pid > 0xFFFFFFFF:
        return False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    synchronize = 0x00100000
    wait_object_0 = 0x00000000
    wait_timeout = 0x00000102
    wait_failed = 0xFFFFFFFF
    error_access_denied = 5
    error_invalid_parameter = 87
    error_not_found = 1168

    handle = kernel32.OpenProcess(synchronize, False, pid)
    if not handle:
        error_code = ctypes.get_last_error()
        if error_code == error_access_denied:
            # The process exists, but this account cannot query its handle.
            return True
        if error_code in (error_invalid_parameter, error_not_found):
            return False
        raise OSError(error_code, ctypes.FormatError(error_code), f"pid={pid}")

    try:
        result = kernel32.WaitForSingleObject(handle, 0)
        if result == wait_timeout:
            return True
        if result == wait_object_0:
            return False
        if result == wait_failed:
            error_code = ctypes.get_last_error()
            raise OSError(error_code, ctypes.FormatError(error_code), f"pid={pid}")
        # Unknown status: preserve a lock rather than risk deleting a live one.
        return True
    finally:
        kernel32.CloseHandle(handle)


def is_process_alive(pid: object) -> bool:
    """Check a PID safely on Windows and POSIX.

    Unknown access/errors are treated conservatively as alive so a transient
    process-inspection failure cannot delete another service's lock.
    """
    if isinstance(pid, bool):
        return False
    try:
        value = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if value <= 0:
        return False

    if os.name == "nt":
        try:
            return _windows_process_is_alive(value)
        except (OSError, SystemError):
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
