"""Read complete audit records and preserve damaged files for inspection."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class LogCorruptionError(RuntimeError):
    """An audit file cannot be used without losing evidence."""


def read_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    with path.open("rb") as stream:
        for number, line in enumerate(stream, start=1):
            if not line.endswith(b"\n"):
                raise LogCorruptionError(
                    f"Incomplete final record in {path}, line {number}. "
                    "The file was kept unchanged. Inspect it before continuing."
                )
            if not line.strip():
                continue
            try:
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError("A record must be an object.")
            except (UnicodeDecodeError, ValueError) as exc:
                raise LogCorruptionError(
                    f"Corrupt record in {path}, line {number}: {exc}. "
                    "The file was kept unchanged. Inspect it before continuing."
                ) from exc
            records.append(value)
    return records


def append_record(path: Path, record: dict[str, Any]) -> None:
    """Append after the caller has read and checked the existing records."""
    with path.open("ab") as stream:
        stream.write(
            (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        )
        stream.flush()
        os.fsync(stream.fileno())
