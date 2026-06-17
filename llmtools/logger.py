"""Shared logging setup for CodeAuditAgent entry points.

Configures dual-handler logging:
- Console (stderr): INFO level, simple format
- File: DEBUG level, detailed format with module names

Usage:
    from llmtools.logger import setup_logging
    setup_logging(log_dir=Path("/tmp"), sarif_path=Path("SAGA.sarif"))
"""

import logging
import sys
from datetime import datetime
from pathlib import Path


def setup_logging(log_dir: Path, sarif_path: Path) -> None:
    """Configure root logger with console and file handlers.

    Console format:   timestamp - LEVEL - message
    File format:      timestamp - LEVEL - module - message

    Log file is named ``{sarif_stem}_{timestamp}.log`` in ``log_dir``.

    Args:
        log_dir: Directory to write the log file.
        sarif_path: Path to the SARIF file (used to derive log filename).
    """
    log_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sarif_stem = Path(sarif_path).stem
    log_file = log_dir / f"{sarif_stem}_{timestamp}.log"

    # Clear any existing handlers so basicConfig calls from imports don't interfere
    root = logging.getLogger()
    for h in root.handlers[:]:
        root.removeHandler(h)

    root.setLevel(logging.DEBUG)

    # Console: INFO only, simple format
    console_fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(console_fmt)
    root.addHandler(console_handler)

    # File: DEBUG, detailed format with module name
    file_fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    file_handler = logging.FileHandler(str(log_file), encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(file_fmt)
    root.addHandler(file_handler)

    logging.getLogger(__name__).info("Log file: %s", log_file)
