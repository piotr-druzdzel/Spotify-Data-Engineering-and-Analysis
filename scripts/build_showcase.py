#!/usr/bin/env python3
"""Rebuild reports/latest, the report that is committed, from the seed alone.

The warehouse in data/ also holds whatever you ingested yourself, so a report written from it
would publish your own listening history with the next commit. This script builds a separate
warehouse in a temporary folder that contains nothing but the committed seed, and takes its
settings from pyproject.toml only, ignoring .env and the environment. The result is exactly
what tests/test_seed.py expects to find in reports/latest.

Usage::

    uv run python scripts/build_showcase.py      # or: make showcase
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import tomllib
from pathlib import Path

from playlog import warehouse
from playlog.config import Settings
from playlog.report import build

REPO_ROOT = Path(__file__).resolve().parents[1]
SHOWCASE_DIR = REPO_ROOT / "reports" / "latest"


def main() -> None:
    configured = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["tool"]["playlog"]
    with tempfile.TemporaryDirectory() as scratch:
        data = Path(scratch) / "data"
        shutil.copytree(REPO_ROOT / "data" / "seed", data / "seed")
        settings = Settings(
            data_dir=data,
            token_file=Path(scratch) / "token.json",
            include_seed=True,
            **configured,
        )
        warehouse.build(settings)
        connection = warehouse.connect(settings.warehouse_path, read_only=True)
        try:
            failed = [check.name for check in warehouse.run_checks(connection) if not check.passed]
        finally:
            connection.close()
        if failed:
            sys.exit(f"Data-quality checks failed on the seed: {', '.join(failed)}")
        report = build.generate(settings, SHOWCASE_DIR)
    print(f"showcase written to {report.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
