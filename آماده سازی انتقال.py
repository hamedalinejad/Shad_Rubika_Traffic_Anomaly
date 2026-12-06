from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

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
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".git", "node_modules", ".venv", "venv", ".idea", ".vscode",
}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def require_paths(base: Path, paths: tuple[str, ...]) -> None:
    missing = [name for name in paths if not (base / name).exists()]
    if missing:
        formatted = "\n".join(f"  - {name}" for name in missing)
        raise FileNotFoundError(f"Required transfer content is missing:\n{formatted}")


def add_directory(archive: zipfile.ZipFile, source: Path, archive_root: str) -> None:
    if source.is_file():
        if source.suffix.lower() not in SKIP_SUFFIXES and source.name != ".DS_Store":
            archive.write(source, f"{archive_root}/{source.name}")
        return

    # Store an explicit directory entry, including when a selected directory is empty.
    archive.writestr(f"{archive_root}/", "")
    for path in sorted(source.rglob("*")):
        if any(part in SKIP_DIRS for part in path.relative_to(source).parts):
            continue
        if path.is_dir():
            continue
        if path.is_symlink() or path.suffix.lower() in SKIP_SUFFIXES or path.name == ".DS_Store":
            continue
        relative = path.relative_to(source).as_posix()
        archive.write(path, f"{archive_root}/{relative}")


def build_zip(destination: Path, base: Path, directories: tuple[str, ...], files: tuple[str, ...], prefix: str = "") -> None:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=8) as archive:
        for name in directories:
            add_directory(archive, base / name, f"{prefix}{name}")
        for name in files:
            path = base / name
            if path.is_symlink() or path.suffix.lower() in SKIP_SUFFIXES:
                raise RuntimeError(f"Refusing to package a symlink or bytecode file: {path}")
            archive.write(path, f"{prefix}{name}")


def main() -> int:
    if not DASHBOARD.is_dir():
        raise FileNotFoundError(f"Dashboard directory not found: {DASHBOARD}")

    require_paths(ROOT, CORE_DIRS + CORE_FILES)
    require_paths(DASHBOARD, DASHBOARD_FILES + ("dashboard_api",))

    print("[1/3] Running web-dashboard > npm run build", flush=True)
    subprocess.run(["npm", "run", "build"], cwd=DASHBOARD, check=True)

    if not (DASHBOARD / "dist").is_dir():
        raise FileNotFoundError("Dashboard build completed without creating web-dashboard/dist.")
    require_paths(DASHBOARD, DASHBOARD_DIRS + DASHBOARD_FILES)

    OUTPUT.mkdir(parents=True, exist_ok=True)
    core_zip = OUTPUT / "application-core.zip"
    dashboard_zip = OUTPUT / "web-dashboard.zip"

    print("[2/3] Creating application-core.zip", flush=True)
    build_zip(core_zip, ROOT, CORE_DIRS, CORE_FILES)

    print("[3/3] Creating web-dashboard.zip", flush=True)
    # Keep the web-dashboard folder itself as the archive's top-level directory.
    build_zip(dashboard_zip, DASHBOARD, DASHBOARD_DIRS, DASHBOARD_FILES, prefix="web-dashboard/")

    print("\nTransfer packages created successfully (only the explicitly selected paths were included):")
    print(f"  Core:      {core_zip}")
    print(f"  Dashboard: {dashboard_zip}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: npm build failed (exit code {exc.returncode}). ZIP files were not created.", file=sys.stderr)
        raise SystemExit(exc.returncode or 1)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
