"""The landing zone: every API response is stored exactly as it was received.

Nothing is parsed, filtered or renamed here. Each response is wrapped in a small envelope that
records where it came from, and written to its own file. Everything downstream (the warehouse,
the report) can therefore be rebuilt from scratch at any time, and a bug in a transformation can
never destroy source data.

Layout::

    <root>/<dataset>/<fetched_at>[_<suffix>].json.gz
"""

from __future__ import annotations

import gzip
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FILE_TIMESTAMP_FORMAT = "%Y-%m-%dT%H%M%SZ"
FILE_SUFFIX = ".json.gz"


def file_stem(moment: datetime, suffix: str = "") -> str:
    """'2026-12-23T091500Z' or '2026-12-23T091500Z_<suffix>' for a moment in time."""
    stem = moment.astimezone(UTC).strftime(FILE_TIMESTAMP_FORMAT)
    return f"{stem}_{suffix}" if suffix else stem


def write_response(
    root: Path,
    *,
    dataset: str,
    fetched_at: datetime,
    path: str,
    params: Mapping[str, Any],
    payload: Any,
    origin: str = "api",
    suffix: str = "",
    stem: str | None = None,
    replace: bool = False,
) -> Path:
    """Write one API response to the landing zone and return the file it was written to.

    The output is byte-for-byte deterministic for the same input (stable JSON encoding, gzip
    header without a timestamp), so writing the same response twice is a no-op. A file is never
    silently replaced by different content: that is an error unless ``replace`` says it is meant.

    The bytes go to a temporary file first, are flushed to disk and only then renamed into
    place. A crash can leave a stray ``.tmp`` file behind, but never a half-written file under a
    name that a later run would read as data.
    """
    if fetched_at.tzinfo is None:
        raise ValueError("fetched_at must be timezone-aware")
    fetched_at = fetched_at.astimezone(UTC)

    record = {
        "dataset": dataset,
        "fetched_at": fetched_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "origin": origin,
        "request": {"path": path, "params": dict(params)},
        "payload": payload,
    }
    encoded = gzip.compress(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0
    )

    directory = root / dataset
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{stem or file_stem(fetched_at, suffix)}{FILE_SUFFIX}"
    if target.exists():
        if target.read_bytes() == encoded:
            return target
        if not replace:
            raise FileExistsError(f"{target} already holds a different response")

    # The temporary name ends in .tmp, which none of the readers' patterns match.
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".landing-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temporary).replace(target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def read_response(file: Path) -> dict[str, Any]:
    """Read one landed response back, envelope included."""
    with gzip.open(file, "rt", encoding="utf-8") as handle:
        record: dict[str, Any] = json.load(handle)
    return record


def data_files(directory: Path, pattern: str) -> list[Path]:
    """The files in ``directory`` that match ``pattern``, sorted, without hidden files.

    ``Path.glob`` also returns dotfiles, and a dotfile here is somebody's temporary file.
    """
    return sorted(file for file in directory.glob(pattern) if not file.name.startswith("."))


def list_responses(root: Path, dataset: str) -> list[Path]:
    """All landed files of a dataset, oldest first (file names start with a timestamp)."""
    return data_files(root / dataset, f"*{FILE_SUFFIX}")
