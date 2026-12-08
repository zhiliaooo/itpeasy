"""Convenience root launcher so users can run `python itp.py <command>` without setting PYTHONPATH."""

from __future__ import annotations

from pathlib import Path
import sys

SRC_DIR = str(Path(__file__).resolve().parent / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from itpeasy.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
