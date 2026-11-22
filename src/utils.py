from pathlib import Path
from datetime import datetime, timezone, timedelta
import logging
import shutil
from logging.handlers import RotatingFileHandler

# ------------------------------------------------------------
# Paths
# ------------------------------------------------------------
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_RAW = ROOT_DIR / "data" / "raw"
DATA_HISTORICAL = ROOT_DIR / "data" / "historical"
DATA_BASELINE = ROOT_DIR / "data" / "baseline"
DATA_RESULTS = ROOT_DIR / "data" / "results"
DATA_REPORTS = ROOT_DIR / "data" / "reports"
DATA_INBOX = ROOT_DIR / "data" / "inbox"
DATA_BUS = ROOT_DIR / "data" / "bus"
LOGS_DIR = ROOT_DIR / "data" / "logs"
CONFIG_DIR = ROOT_DIR / "config"
COLLECTOR_DIR = ROOT_DIR / "collector"

# ------------------------------------------------------------
# Constants
# ------------------------------------------------------------
SERIES_ID = "SHAD_RUBIKA_TRAFFIC"
TIMEZONE_IRAN = timezone(timedelta(hours=3, minutes=30))

WEEKDAY_MAP = {
    5: 0,  # Saturday  → 0
    6: 1,  # Sunday    → 1
    0: 2,  # Monday    → 2
    1: 3,  # Tuesday   → 3
    2: 4,  # Wednesday → 4
    3: 5,  # Thursday  → 5
    4: 6,  # Friday    → 6
}

WEEKDAY_NAMES = {
    0: "Saturday",
    1: "Sunday",
    2: "Monday",
    3: "Tuesday",
    4: "Wednesday",
    5: "Thursday",
    6: "Friday",
}

# ------------------------------------------------------------
# Logging
# ------------------------------------------------------------
def _migrate_legacy_app_logs() -> None:
    """Move old root-level app.log rotations into the canonical data/logs folder."""
    legacy_dir = ROOT_DIR / "logs"
    if not legacy_dir.is_dir():
        return
    for source in sorted(legacy_dir.glob("app.log*")):
        if not source.is_file():
            continue
        destination = LOGS_DIR / source.name
        if destination.exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            destination = LOGS_DIR / f"{source.name}.legacy-{stamp}"
        try:
            shutil.move(str(source), str(destination))
        except OSError:
            # Keep the legacy file in place if it is locked or cannot be moved.
            continue

def setup_logger(name: str = "anomaly") -> logging.Logger:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_app_logs()
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)

    if not logger.handlers:
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )

        # Console: warnings/errors only (keep CLI clean)
        ch = logging.StreamHandler()
        ch.setLevel(logging.WARNING)
        ch.setFormatter(formatter)
        logger.addHandler(ch)

        # File: full INFO trail for audit
        # Keep long-running Baseline/History workflows from growing app.log
        # without bound. Retain a small, predictable audit window on disk.
        fh = RotatingFileHandler(
            LOGS_DIR / "app.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        fh.setLevel(logging.INFO)
        fh.setFormatter(formatter)
        logger.addHandler(fh)

    return logger

def short_path(path: Path | str) -> str:
    """Path relative to project root when possible."""
    p = Path(path)
    try:
        return str(p.resolve().relative_to(ROOT_DIR.resolve()))
    except Exception:
        return str(p)
