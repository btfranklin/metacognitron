"""Coding tools and controlled access to the shared workspace."""

import asyncio
import difflib
import json
import os
import signal
import stat
from collections.abc import Iterator
from importlib import resources
from itertools import islice
from pathlib import Path
from typing import Any, Callable, TextIO

from metacognitron.core.provider import ToolRejectedError, ToolSet
from metacognitron.core.store import RunStore

MAX_FILE_BYTES = 2_000_000
MAX_COMMAND_BYTES = 4_000_000
FILE_LIST_LIMIT = 4000
SEARCH_MATCH_LIMIT = 200
FILE_LIST_LIMIT_NOTICE = "[File list limit reached. Use a narrower glob.]"
_SEARCH_CHUNK_SIZE = 65536
_LINE_EXCERPT_LIMIT = 1600


def _open_regular_file(name: str, flags: int) -> int:
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Use a regular file path.")
    except (OSError, ValueError):
        os.close(fd)
        raise
    return fd


def _matching_lines(stream: TextIO, pattern: str) -> Iterator[tuple[int, str]]:
    number = 0
    while chunk := stream.readline(_SEARCH_CHUNK_SIZE):
        number += 1
        length = 0
        excerpt = None
        overlap = ""
        while chunk:
            if "\0" in chunk:
                raise ValueError("The file contains binary data.")
            segment = chunk.removesuffix("\n")
            length += len(segment)
            if excerpt is None:
                sample = overlap + segment
                offset = sample.find(pattern)
                if offset >= 0:
                    context = max(0, (_LINE_EXCERPT_LIMIT - len(pattern)) // 2)
                    start = max(0, offset - context) if len(sample) > _LINE_EXCERPT_LIMIT else 0
                    excerpt = sample[start : start + _LINE_EXCERPT_LIMIT]
                elif len(pattern) > 1:
                    overlap = sample[-(len(pattern) - 1) :]
            if chunk.endswith("\n"):
                break
            chunk = stream.readline(_SEARCH_CHUNK_SIZE)
        if excerpt is not None:
            if length > _LINE_EXCERPT_LIMIT:
                excerpt += " [Line excerpt truncated.]"
            yield number, excerpt


def definition(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
        "strict": True,
    }


STRING = {"type": "string"}
INTEGER = {"type": "integer"}


class TeamTools:
    def __init__(self, swarm: Any, agent_id: str, domain_tools: ToolSet | None = None):
        self.swarm = swarm
        self.agent_id = agent_id
        self.domain_tools = domain_tools
        self.domain_definitions = domain_tools.definitions() if domain_tools is not None else []
        self.domain_names = {item["name"] for item in self.domain_definitions}

    def definitions(self) -> list[dict[str, Any]]:
        return [
            *self.domain_definitions,
            definition(
                "read_team", "Read current team members, availability, and assigned work.", {}
            ),
            definition(
                "read_shared_context", "Read the complete shared context board with revisions.", {}
            ),
            definition(
                "publish_context",
                "Publish a finding under your own board key. "
                "Use revision 0 for a new key. Existing keys require the current revision.",
                {"key": STRING, "text": STRING, "revision": INTEGER},
            ),
            definition(
                "assign_task",
                "Assign a bounded part of your user task to an available existing agent. "
                "Read the team state and choose an available peer. Do not duplicate assigned work.",
                {"agent_id": STRING, "task": STRING},
            ),
            definition(
                "delegate_task",
                "Create a worker for a bounded task when no suitable existing agent is available. "
                "Name the worker for its job. Use a distinct name of up to 48 characters.",
                {"name": STRING, "task": STRING},
            ),
            definition(
                "inspect_agent",
                "Inspect another agent's task, status, and result.",
                {"agent_id": STRING},
            ),
            definition(
                "wait_for_agent",
                "Wait up to 20 seconds for a delegated task to finish.",
                {"agent_id": STRING},
            ),
            definition(
                "read_agent_artifact",
                resources.files("metacognitron.swarm")
                .joinpath("prompts/read-agent-artifact.md")
                .read_text()
                .strip(),
                {
                    "agent_id": STRING,
                    "run_id": STRING,
                    "reference": STRING,
                    "offset": INTEGER,
                    "limit": INTEGER,
                },
            ),
            definition(
                "message_agent",
                "Send an observation to another agent. This is not a user instruction. "
                "It can wake a completed peer within the same assigned task. "
                "Use assign_task to start work on an idle peer.",
                {"agent_id": STRING, "text": STRING},
            ),
        ]

    def event(self, kind: str, text: str, **payload: Any) -> None:
        self.swarm.emit(kind, self.agent_id, text, payload)

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> object:
        signal = self.swarm.pause_signals.get(self.agent_id)
        if signal:
            engine = self.swarm.engines.get(self.agent_id)
            if engine is None:
                while not signal.is_set():
                    await signal.wait()
            else:
                await engine.wait_while_paused(signal)
        available = {tool["name"] for tool in self.definitions()}
        if name not in available:
            raise ToolRejectedError("This tool is not available with the current permissions.")
        self._check_instructions()
        if self.domain_tools is not None and name in self.domain_names:
            return await self.domain_tools.execute(name, arguments, call_id)
        try:
            return await self._execute(name, arguments, call_id)
        except (ValueError, KeyError, FileNotFoundError, UnicodeError) as exc:
            raise ToolRejectedError(str(exc)) from exc

    def _check_instructions(self) -> None:
        engine = self.swarm.engines.get(self.agent_id)
        if engine is not None:
            engine.check_action_instructions()

    async def _execute(self, name: str, arguments: dict[str, Any], call_id: str) -> str:
        if name == "read_team":
            self.event("team.read", "Read team state")
            return json.dumps(self.swarm.team(self.agent_id))
        if name == "read_shared_context":
            self.swarm.set_activity(self.agent_id, "sharing", "Reading shared context")
            self.event("shared.read", "Read shared context")
            return json.dumps(self.swarm.records.shared())
        if name == "publish_context":
            self.swarm.set_activity(self.agent_id, "sharing", "Publishing shared context")
            entry = self.swarm.records.share(
                arguments["key"],
                arguments["text"],
                self.agent_id,
                int(arguments["revision"]),
                run_id=self.swarm.get_agent(self.agent_id)["run_id"],
            )
            self.event("shared.write", f"Published {entry['key']}", entry=entry)
            return json.dumps(entry)
        if name == "assign_task":
            agent = self.swarm.assign_task(self.agent_id, arguments["agent_id"], arguments["task"])
            return json.dumps(
                {"agent_id": agent["id"], "run_id": agent["run_id"], "status": agent["status"]}
            )
        if name == "delegate_task":
            agent = await self.swarm.delegate_task(
                self.agent_id, arguments["name"], arguments["task"], call_id
            )
            return json.dumps({"agent_id": agent["id"], "status": agent["status"]})
        if name == "inspect_agent":
            return json.dumps(self.swarm.get_agent(arguments["agent_id"]))
        if name == "wait_for_agent":
            target = arguments["agent_id"]
            if target == self.agent_id:
                raise ValueError("An agent cannot wait for itself.")
            before = self.swarm.get_agent(target)
            job = self.swarm.jobs.get(target)
            if job:
                try:
                    await asyncio.wait_for(asyncio.shield(job), 20)
                except TimeoutError:
                    pass
            after = self.swarm.get_agent(target)
            if before["run_id"] != after["run_id"]:
                saved = self.swarm.records.assignment(before["run_id"])
                return json.dumps({**before, **saved})
            return json.dumps(after)
        if name == "message_agent":
            self.swarm.send_peer_observation(
                arguments["agent_id"], arguments["text"], sender=self.agent_id
            )
            return "Observation delivered."
        if name == "read_agent_artifact":
            target = self.swarm.get_agent(arguments["agent_id"])
            run_id = str(arguments["run_id"])
            offset, limit = int(arguments["offset"]), int(arguments["limit"])
            if offset < 0 or not 1 <= limit <= 12000:
                raise ValueError(
                    "Use a completed output, a nonnegative offset, and 1 to 12000 characters."
                )
            root = (self.swarm.settings.state_dir / "runs").resolve()
            path = root / run_id
            if (
                not run_id
                or Path(run_id).name != run_id
                or path.is_symlink()
                or not path.is_dir()
                or not path.resolve().is_relative_to(root)
            ):
                raise ValueError("Use a saved run ID from a shared note or worker result.")
            source = RunStore(path)
            checkpoint = source.load_checkpoint()
            if checkpoint["run_id"] != run_id or checkpoint["agent_id"] != target["id"]:
                raise ValueError("This saved run belongs to a different agent.")
            text = source.read_artifact(arguments["reference"], limit=None)
            current = self.swarm.engines[self.agent_id].store
            reference = current.save_artifact(text)
            self.event("shared.read", f"Read saved result from {target['name']}")
            return f"Imported saved result: {reference}\n" + text[offset : offset + limit]
        raise ValueError("Unknown tool.")


class CodingTools(TeamTools):
    def definitions(self) -> list[dict[str, Any]]:
        tools = [
            definition(
                "list_files", "List workspace files. The glob can be empty.", {"glob": STRING}
            ),
            definition(
                "read_file",
                "Read a text file by line. Line numbers start at 1.",
                {"path": STRING, "start_line": INTEGER, "line_count": INTEGER},
            ),
            definition(
                "search_files",
                "Search workspace text with a literal string.",
                {"pattern": STRING, "glob": STRING},
            ),
            definition(
                "write_file",
                "Create or replace a workspace text file. Use an empty "
                "expected value only when the file does not exist. Read before replacing.",
                {"path": STRING, "content": STRING, "expected": STRING},
            ),
            definition(
                "replace_text",
                "Replace one exact occurrence in a workspace file.",
                {"path": STRING, "old": STRING, "new": STRING},
            ),
            definition(
                "apply_patch",
                "Apply a patch with Begin Patch, Add File, Update File, "
                "Delete File, and End Patch headers. Use @@ and space/plus/minus lines.",
                {"patch": STRING},
            ),
            *super().definitions(),
        ]
        if self.swarm.settings.allow_shell:
            tools.append(
                definition(
                    "run_command",
                    "Run a local shell command in the workspace. "
                    "Timeout is 1 to 120 seconds. Output is bounded. Shell access "
                    "is trusted local execution, not a sandbox.",
                    {"command": STRING, "timeout": INTEGER},
                )
            )
        return tools

    def path(self, name: str) -> Path:
        root = self.swarm.settings.workspace.resolve()
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or not name:
            raise ValueError("Use a relative path inside the workspace.")
        if any(
            part in {".git", ".metacognitron", ".venv", "node_modules"} for part in relative.parts
        ):
            raise ValueError("This directory is outside the task file boundary.")
        if any(
            (part == ".env" or part.startswith(".env.")) and part != ".env.example"
            for part in relative.parts
        ):
            raise ValueError("Credential files are outside the task file boundary.")
        path = root / relative
        for parent in (path, *path.parents):
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError("Symbolic links are outside the task file boundary.")
        if not path.resolve().is_relative_to(root):
            raise ValueError("The path leaves the workspace.")
        if path.resolve().is_relative_to(self.swarm.settings.state_dir):
            raise ValueError("Host records are outside the task file boundary.")
        return path

    def _read(self, path: Path) -> str:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("The file is too large. Use search_files to select relevant lines.")
        try:
            return path.read_text()
        except IsADirectoryError as exc:
            raise ValueError("Use a file path instead of a directory path.") from exc

    def _files(self, glob: str) -> tuple[list[str], bool]:
        root = self.swarm.settings.workspace.resolve()
        items: list[str] = []
        for directory, dirs, files in os.walk(root, followlinks=False):
            folder = Path(directory).relative_to(root)
            allowed_dirs = []
            for name in sorted(dirs):
                try:
                    self.path(str(folder / name))
                except (ValueError, OSError):
                    continue
                allowed_dirs.append(name)
            dirs[:] = allowed_dirs
            for name in sorted(files):
                relative = folder / name
                if glob and not relative.full_match(glob):
                    continue
                try:
                    if not self.path(str(relative)).is_file():
                        continue
                except (ValueError, OSError):
                    continue
                if len(items) == FILE_LIST_LIMIT:
                    return sorted(items), True
                items.append(str(relative))
        return sorted(items), False

    def _search_files(self, pattern: str, glob: str) -> str:
        files, list_truncated = self._files(glob)
        found: list[str] = []
        skipped = 0
        for name in files:
            try:
                path = self.path(name)
                with open(path, encoding="utf-8", opener=_open_regular_file) as stream:
                    matches = [
                        f"{name}:{number}:{line}"
                        for number, line in islice(
                            _matching_lines(stream, pattern), SEARCH_MATCH_LIMIT + 1 - len(found)
                        )
                    ]
            except (ValueError, OSError):
                skipped += 1
                continue
            found.extend(matches)
            if len(found) > SEARCH_MATCH_LIMIT:
                break
        lines = found[:SEARCH_MATCH_LIMIT] or ["No matches."]
        if len(found) > SEARCH_MATCH_LIMIT:
            lines.append("[Match limit reached. Use a narrower search.]")
        if list_truncated:
            lines.append(FILE_LIST_LIMIT_NOTICE)
        if skipped:
            lines.append(f"[Skipped {skipped} files that could not be read as UTF-8 text.]")
        return "\n".join(lines)

    async def _execute(self, name: str, arguments: dict[str, Any], call_id: str) -> str:
        if name == "list_files":
            files, truncated = await asyncio.to_thread(self._files, str(arguments["glob"]))
            self.event("workspace.read", "Listed workspace files")
            if truncated:
                files.append(FILE_LIST_LIMIT_NOTICE)
            return "\n".join(files) or "No files matched."
        if name == "read_file":
            path = self.path(arguments["path"])
            start, count = int(arguments["start_line"]), int(arguments["line_count"])
            if start < 1 or not 1 <= count <= 800:
                raise ValueError("Use a start line of at least 1 and 1 to 800 lines.")
            lines = self._read(path).splitlines()
            self.event("workspace.read", f"Read {arguments['path']}", path=arguments["path"])
            body = "\n".join(
                f"{i + 1}: {line}"
                for i, line in enumerate(lines[start - 1 : start - 1 + count], start - 1)
            )
            return f"{len(lines)} total lines\n{body}"
        if name == "search_files":
            pattern = str(arguments["pattern"])
            if not pattern:
                raise ValueError("The search pattern must not be empty.")
            result = await asyncio.to_thread(self._search_files, pattern, str(arguments["glob"]))
            self.event("workspace.read", f"Searched for {pattern[:80]}")
            return result
        if name in {"write_file", "replace_text", "apply_patch"}:
            async with self.swarm.workspace_lock:
                self._check_instructions()
                self.swarm.set_activity(self.agent_id, "writing", "Editing workspace")
                if name == "apply_patch":
                    result = self._patch(arguments["patch"])
                else:
                    path = self.path(arguments["path"])
                    original = self._read(path) if path.is_file() else ""
                    if name == "write_file":
                        if original != arguments["expected"]:
                            raise ValueError("The file changed. Read it again before writing.")
                        content = arguments["content"]
                    else:
                        old = arguments["old"]
                        if not old or original.count(old) != 1:
                            raise ValueError("The old text must occur exactly once.")
                        content = original.replace(old, arguments["new"], 1)
                    self._write(path, content)
                    result = self._diff(arguments["path"], original, content)
                self.event("workspace.write", "Applied workspace edit", tool=name)
                return result
        if name == "run_command":
            timeout = int(arguments["timeout"])
            if not 1 <= timeout <= 120:
                raise ValueError("Timeout must be between 1 and 120 seconds.")
            self.swarm.set_activity(self.agent_id, "running", "Running a command")
            async with self.swarm.workspace_lock:
                self._check_instructions()
                return await run_command(
                    str(arguments["command"]),
                    self.swarm.settings.workspace,
                    timeout,
                    lambda: self.event("workspace.write", "Command finished"),
                )
        return await super()._execute(name, arguments, call_id)

    def _write(self, path: Path, content: str) -> None:
        if len(content.encode()) > MAX_FILE_BYTES:
            raise ValueError("The output file exceeds the file size limit.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def _diff(self, path: str, old: str, new: str) -> str:
        return (
            "\n".join(
                difflib.unified_diff(
                    old.splitlines(), new.splitlines(), fromfile=path, tofile=path, lineterm=""
                )
            )
            or "No change."
        )

    def _patch(self, patch: str) -> str:
        lines = patch.splitlines()
        if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
            raise ValueError("Use Begin Patch and End Patch headers.")
        changes: list[tuple[Path, str | None, str]] = []
        i = 1
        while i < len(lines) - 1:
            header = lines[i]
            if not header.startswith(("*** Add File: ", "*** Update File: ", "*** Delete File: ")):
                raise ValueError("Each patch section must have a file header.")
            operation, name = header[4:].split(": ", 1)
            path = self.path(name)
            old = self._read(path) if path.is_file() else ""
            i += 1
            section: list[str] = []
            while i < len(lines) - 1 and not lines[i].startswith("*** "):
                section.append(lines[i])
                i += 1
            if operation == "Add File":
                if path.exists() or any(not line.startswith("+") for line in section):
                    raise ValueError("Add File needs a new path and plus-prefixed content.")
                new: str | None = "\n".join(line[1:] for line in section) + "\n"
            elif operation == "Delete File":
                if not path.is_file() or section:
                    raise ValueError("Delete File needs an existing file and no body.")
                new = None
            else:
                if not path.is_file():
                    raise ValueError("Update File needs an existing file.")
                lines_in_file = old.splitlines()
                chunks: list[list[str]] = [[]]
                for line in section:
                    if line.startswith("@@"):
                        if chunks[-1]:
                            chunks.append([])
                    elif line == "*** End of File":
                        continue
                    elif line and line[0] in " +-":
                        chunks[-1].append(line)
                    else:
                        raise ValueError("Patch lines need a space, plus, or minus prefix.")
                for chunk in chunks:
                    before = [line[1:] for line in chunk if line[0] in " -"]
                    after = [line[1:] for line in chunk if line[0] in " +"]
                    matches = [
                        start for start, line in enumerate(lines_in_file)
                        if before and line == before[0]
                        and lines_in_file[start : start + len(before)] == before
                    ]
                    if len(matches) != 1:
                        raise ValueError("Each patch hunk must match exactly once.")
                    start = matches[0]
                    lines_in_file[start : start + len(before)] = after
                new = "\n".join(lines_in_file)
                if lines_in_file and old.endswith("\n"):
                    new += "\n"
            if any(p == path for p, _, _ in changes):
                raise ValueError("Use one section per file.")
            if new is not None and len(new.encode()) > MAX_FILE_BYTES:
                raise ValueError("The output file exceeds the file size limit.")
            changes.append((path, new, old))
        # Validate all hunks before any file changes.
        for path, new, _ in changes:
            if new is None:
                path.unlink()
            else:
                self._write(path, new)
        return "\n".join(
            self._diff(str(path.relative_to(self.swarm.settings.workspace)), old, new or "")
            for path, new, old in changes
        )


async def run_command(
    command: str, workspace: Path, timeout: int, finished: Callable[[], None]
) -> str:
    env = {
        name: os.environ[name]
        for name in ("PATH", "LANG", "LC_ALL", "TMPDIR")
        if name in os.environ
    }
    process = await asyncio.create_subprocess_exec(
        "/bin/sh",
        "-c",
        command,
        cwd=workspace,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    chunks: list[bytes] = []
    size = 0
    reason = ""

    def stop() -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    async def drain() -> None:
        nonlocal size, reason
        assert process.stdout is not None
        while data := await process.stdout.read(65536):
            room = MAX_COMMAND_BYTES - size
            chunks.append(data[:room])
            size += min(len(data), room)
            if len(data) > room:
                reason = "Output limit reached. The command was stopped."
                stop()
                break
        await process.wait()

    try:
        await asyncio.wait_for(drain(), timeout)
    except TimeoutError:
        reason = "Timeout reached. The command was stopped."
        stop()
        await process.wait()
    except asyncio.CancelledError:
        stop()
        await process.wait()
        raise
    finally:
        finished()
    return f"Exit code: {process.returncode}\n{reason}\n" + b"".join(chunks).decode(
        errors="replace"
    )
