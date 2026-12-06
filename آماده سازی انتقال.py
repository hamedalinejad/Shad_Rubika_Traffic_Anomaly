from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent
DASHBOARD = ROOT / "web-dashboard"
OUTPUT = ROOT / "transfer-packages"

CORE_DIRS = (
    "collector",
    "collector_v4",
    "config",
    "core",
    "history_collector",
    "scripts",
    "src",
    "tests",
)
CORE_FILES = (
    "launch_all.bat",
    "main.py",
    "process_utils.py",
    "run_collector.py",
    "run_collector_v4.py",
    "run_core.py",
    "run_dashboard.bat",
    "run_dashboard.py",
)
DASHBOARD_DIRS = ("dashboard_api", "dist")
DASHBOARD_FILES = ("copy-server.cjs", "index.html", "server.py")
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".venv", "venv", ".idea", ".vscode",
}
SKIP_FILES = {".DS_Store", "Thumbs.db"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def require_paths(base: Path, directories: Iterable[str], files: Iterable[str]) -> None:
    missing = [name for name in directories if not (base / name).is_dir()]
    missing.extend(name for name in files if not (base / name).is_file())
    if missing:
        formatted = "\n".join(f"  - {base / name}" for name in missing)
        raise FileNotFoundError("Required transfer content is missing:\n" + formatted)


def add_directory_tree(archive: zipfile.ZipFile, source: Path, archive_name: str) -> int:
    """Add only files below one explicitly selected directory."""
    archive_name = archive_name.strip("/")
    archive.writestr(archive_name + "/", "")
    added = 0

    for current, directories, filenames in os.walk(source, topdown=True, followlinks=False):
        current_path = Path(current)
        directories[:] = sorted(
            name for name in directories
            if name not in SKIP_DIRS
            and not (current_path / name).is_symlink()
        )
        for filename in sorted(filenames):
            path = current_path / filename
            if (
                filename in SKIP_FILES
                or path.suffix.lower() in SKIP_SUFFIXES
                or path.is_symlink()
                or not path.is_file()
            ):
                continue
            relative = path.relative_to(source).as_posix()
            archive.write(path, f"{archive_name}/{relative}")
            added += 1
    return added


def add_selected_file(archive: zipfile.ZipFile, source: Path, archive_name: str) -> None:
    if source.is_symlink() or not source.is_file():
        raise FileNotFoundError(f"Required file is missing or is a symbolic link: {source}")
    archive.write(source, archive_name)


def create_archive(destination: Path, add_contents) -> tuple[Path, int]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with zipfile.ZipFile(
            temporary,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
        ) as archive:
            count = add_contents(archive)
        temporary.replace(destination)
        return destination, count
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def build_core_archive() -> tuple[Path, int]:
    require_paths(ROOT, CORE_DIRS, CORE_FILES)

    def add(archive: zipfile.ZipFile) -> int:
        count = 0
        for directory in CORE_DIRS:
            count += add_directory_tree(archive, ROOT / directory, directory)
        for filename in CORE_FILES:
            add_selected_file(archive, ROOT / filename, filename)
            count += 1
        return count

    return create_archive(OUTPUT / "application-core.zip", add)


def build_dashboard_archive() -> tuple[Path, int]:
    require_paths(DASHBOARD, DASHBOARD_DIRS, DASHBOARD_FILES)
    if not (DASHBOARD / "dist" / "index.html").is_file():
        raise FileNotFoundError("web-dashboard/dist/index.html was not produced by npm run build.")

    def add(archive: zipfile.ZipFile) -> int:
        archive.writestr("web-dashboard/", "")
        count = 0
        for directory in DASHBOARD_DIRS:
            count += add_directory_tree(
                archive,
                DASHBOARD / directory,
                f"web-dashboard/{directory}",
            )
        for filename in DASHBOARD_FILES:
            add_selected_file(
                archive,
                DASHBOARD / filename,
                f"web-dashboard/{filename}",
            )
            count += 1
        return count

    return create_archive(OUTPUT / "web-dashboard.zip", add)


def main() -> int:
    if not DASHBOARD.is_dir():
        print(f"ERROR: Missing dashboard directory: {DASHBOARD}", file=sys.stderr)
        return 2
    if not (DASHBOARD / "package.json").is_file():
        print(f"ERROR: Missing build manifest: {DASHBOARD / 'package.json'}", file=sys.stderr)
        return 2

    print("[1/3] Running exactly: web-dashboard > npm run build", flush=True)
    result = subprocess.run(
        "npm run build",
        cwd=str(DASHBOARD),
        shell=True,
        check=False,
    )
    if result.returncode != 0:
        print(
            f"ERROR: npm run build failed (exit code {result.returncode}). "
            "No new transfer ZIP files were created.",
            file=sys.stderr,
        )
        return result.returncode or 1

    print("[2/3] Creating application-core.zip from the exact root whitelist", flush=True)
    try:
        core_zip, core_count = build_core_archive()
        print(f"      Created: {core_zip} ({core_count} files)")

        print("[3/3] Creating web-dashboard.zip from its exact deployment whitelist", flush=True)
        dashboard_zip, dashboard_count = build_dashboard_archive()
        print(f"      Created: {dashboard_zip} ({dashboard_count} files)")
    except Exception as exc:
        print(f"ERROR: Transfer package creation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print("\nTransfer preparation completed successfully.")
    print(f"Output directory: {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
