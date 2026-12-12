"""Append-only event, artifact, and checkpoint storage for one run."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .jsonl import append_record, read_records


class RunStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self.artifacts_dir = self.root / "artifacts"
        self.artifacts_dir.mkdir(exist_ok=True)
        self.checkpoints_dir = self.root / "checkpoints"
        self.checkpoints_dir.mkdir(exist_ok=True)
        self._stamp: tuple[int, ...] | None = None
        self._count = 0
        self._actions: list[dict[str, Any]] = []
        self._calls: dict[str, str] = {}

    def _log_stamp(self) -> tuple[int, ...] | None:
        try:
            stat = self.events_path.stat()
        except FileNotFoundError:
            return None
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    @staticmethod
    def _signature(name: str, arguments: dict[str, Any]) -> str:
        data = json.dumps([name, arguments], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(data.encode()).hexdigest()

    def _index(self, kind: str, payload: dict[str, Any]) -> None:
        self._count += 1
        if kind in {"tool_action_started", "tool_action_rejected"} and "arguments" in payload:
            self._calls[payload["call_id"]] = self._signature(
                payload["name"], payload["arguments"]
            )
        if kind in {"tool_action_completed", "tool_action_rejected", "tool_action_unknown"}:
            self._actions.append({
                "call_id": payload["call_id"],
                "tool": payload["name"],
                "outcome": kind,
                "artifact": payload.get("artifact"),
            })

    def _refresh(self) -> None:
        # Revalidate external changes. Keep large requests and results on disk.
        stamp = self._log_stamp()
        if stamp == self._stamp:
            return
        events = self.events()
        self._count = 0
        self._actions.clear()
        self._calls.clear()
        for event in events:
            self._index(event["kind"], event["payload"])
        self._stamp = stamp

    @property
    def event_count(self) -> int:
        self._refresh()
        return self._count

    def action_records(self) -> list[dict[str, Any]]:
        self._refresh()
        return [item.copy() for item in self._actions]

    def matches_action(self, call_id: str, name: str, arguments: dict[str, Any]) -> bool:
        self._refresh()
        return self._calls.get(call_id) == self._signature(name, arguments)

    def append(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        event = {"seq": self.event_count, "kind": kind, "payload": payload}
        append_record(self.events_path, event)
        self._index(kind, payload)
        self._stamp = self._log_stamp()
        return event

    def events(self, start: int = 0) -> list[dict[str, Any]]:
        return read_records(self.events_path)[start:]

    def save_artifact(self, text: str) -> str:
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        target = self.artifacts_dir / digest
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            target.unlink()
        if not target.exists():
            fd, temp_name = tempfile.mkstemp(dir=self.artifacts_dir, prefix=".artifact-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, target)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
        return f"artifact:{digest}"

    def read_artifact(self, reference: str, offset: int = 0, limit: int | None = 12000) -> str:
        if not reference.startswith("artifact:") or offset < 0 or (limit is not None and limit < 0):
            raise ValueError("Invalid artifact reference or range.")
        digest = reference.removeprefix("artifact:")
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("Invalid artifact reference.")
        path = self.artifacts_dir / digest
        if not path.is_file():
            raise FileNotFoundError(reference)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise OSError(f"Artifact contents do not match their reference: {reference}")
        end = offset + limit if limit is not None else None
        return data.decode("utf-8")[offset:end]

    def save_checkpoint(self, state: dict[str, Any]) -> Path:
        name = f"checkpoint-{self.event_count:08d}.json"
        target = self.checkpoints_dir / name
        encoded = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
        fd, temp_name = tempfile.mkstemp(dir=self.checkpoints_dir, prefix=".checkpoint-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, target)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        return target

    def load_checkpoint(self, path: str | Path | None = None) -> dict[str, Any]:
        if path is None:
            choices = sorted(self.checkpoints_dir.glob("checkpoint-*.json"))
            if not choices:
                raise FileNotFoundError("No checkpoint exists.")
            target = choices[-1]
        else:
            target = Path(path)
        return json.loads(target.read_text(encoding="utf-8"))
