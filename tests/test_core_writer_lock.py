"""Cross-process Core writer lock and stale-lock migration tests."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.worker import CoreWorker

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _worker() -> CoreWorker:
    return CoreWorker.__new__(CoreWorker)


class CoreWriterLockTests(unittest.TestCase):
    def test_lock_is_reentrant_for_one_worker_and_released_for_the_next(self):
        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "core-writer.lock"
            with patch("core.worker.CORE_WRITER_LOCK_PATH", lock_path):
                first = _worker()
                second = _worker()
                with first.exclusive_service_lock():
                    with first._exclusive_cycle_lock():
                        pass
                    with self.assertRaisesRegex(RuntimeError, "Another Core process is already active"):
                        with second.exclusive_service_lock():
                            pass

                self.assertTrue(lock_path.is_file())
                self.assertIn("CORE_WRITER_OS_LOCK_V2", lock_path.read_text(encoding="utf-8"))
                # The persistent file is metadata only; released ownership is reusable.
                with second.exclusive_service_lock():
                    pass

    def test_live_legacy_pid_lock_is_never_stolen(self):
        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "core-writer.lock"
            lock_path.write_text(str(os.getpid()) + chr(9) + "legacy-token" + chr(9) + "0" + chr(10), encoding="utf-8")
            with patch("core.worker.CORE_WRITER_LOCK_PATH", lock_path):
                with self.assertRaisesRegex(RuntimeError, "legacy lock"):
                    with _worker().exclusive_service_lock():
                        pass

    def test_dead_legacy_pid_lock_is_recovered(self):
        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "core-writer.lock"
            lock_path.write_text("99999999" + chr(9) + "dead-token" + chr(9) + "1" + chr(10), encoding="utf-8")
            with patch("core.worker.CORE_WRITER_LOCK_PATH", lock_path):
                with _worker().exclusive_service_lock():
                    pass
                self.assertIn("CORE_WRITER_OS_LOCK_V2", lock_path.read_text(encoding="utf-8"))

    def test_operating_system_releases_writer_lock_after_owner_is_killed(self):
        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "core-writer.lock"
            ready_path = Path(temp) / "owner-ready.txt"
            child_code = """
import sys
from pathlib import Path
import core.worker as worker_module
from core.worker import CoreWorker

worker_module.CORE_WRITER_LOCK_PATH = Path(sys.argv[1])
worker = CoreWorker.__new__(CoreWorker)
with worker.exclusive_service_lock():
    Path(sys.argv[2]).write_text("locked", encoding="utf-8")
    sys.stdin.readline()
"""
            child = subprocess.Popen(
                [sys.executable, "-c", child_code, str(lock_path), str(ready_path)],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 10
                while not ready_path.exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(
                    ready_path.exists(),
                    "Child Core process did not acquire the writer lock: "
                    + (child.stderr.read() if child.poll() is not None and child.stderr else ""),
                )
                with patch("core.worker.CORE_WRITER_LOCK_PATH", lock_path):
                    with self.assertRaisesRegex(RuntimeError, "Another Core process is already active"):
                        with _worker().exclusive_service_lock():
                            pass
                child.kill()
                child.wait(timeout=10)
                with patch("core.worker.CORE_WRITER_LOCK_PATH", lock_path):
                    with _worker().exclusive_service_lock():
                        pass
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
                if child.stdin:
                    child.stdin.close()
                if child.stderr:
                    child.stderr.close()


if __name__ == "__main__":
    unittest.main()
