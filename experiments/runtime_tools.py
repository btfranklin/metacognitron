"""One workspace and the same authorization checks for both tool interfaces."""

import asyncio
import base64
import fnmatch
import json
from pathlib import PurePosixPath

from metacognitron.core import ToolRejectedError
from metacognitron.swarm.tools import STRING, CodingTools, TeamTools, definition

from .sandbox import ROOT, Tree, run, validate


def variants():
    return dict(
        section.split("\n", 1)
        for section in (ROOT / "prompts/variants.md").read_text().strip().split("\n\n")
    )


def save(tree: Tree, path: str, value: bytes):
    validate({**tree, path: value})
    tree[path] = value


class LabTools:
    def __init__(self, swarm, agent_id):
        self.swarm = swarm
        self.agent_id = agent_id
        self.team = TeamTools(swarm, agent_id)
        trial = swarm.trial
        allowed = set()
        if trial["agents"] > 1:
            allowed.update(["delegate_task", "assign_task", "wait_for_agent", "read_team"])
            if trial["channel"] in ("both", "notes"):
                allowed.update(["publish_context", "read_shared_context"])
            if trial["channel"] in ("both", "messages"):
                allowed.add("message_agent")
        self.ops = {d["name"]: d for d in self.team.definitions() if d["name"] in allowed}
        if trial["share"]:
            self.ops["share_memory"] = definition(
                "share_memory",
                "Publish an exact excerpt of your current working memory.",
                {"key": STRING, "excerpt": STRING},
            )
        self.editable = trial["memory"] == "clm"
        self.structured = trial["interface"] == "structured"

    def prompt(self):
        team = ""
        if self.ops:
            operations = [
                dict(op=k, **{n: d["type"] for n, d in spec["parameters"]["properties"].items()})
                for k, spec in self.ops.items()
            ]
            team = (ROOT / "prompts/team.md").read_text().format(operations=json.dumps(operations))
        return (
            (ROOT / "prompts/system.md")
            .read_text()
            .format(memory=variants()["CLM" if self.editable else "SUMMARY"], team=team)
        )

    def definitions(self):
        names = {"list_files", "search_files", "read_file", "replace_text", "write_file"}
        result = [
            d
            for d in CodingTools(self.swarm, self.agent_id).definitions()
            if d["name"] == "run_command" or (self.structured and d["name"] in names)
        ]
        for tool in result:
            if tool["name"] == "run_command":
                tool["description"] = variants()["SHELL"]
        if self.structured:
            result.extend(self.ops.values())
        return result

    def team_files(self):
        if not self.ops:
            return {}
        s = self.swarm
        return {
            "agents/state.json": json.dumps(s.roster(self.agent_id)).encode(),
            "messages/inbox.json": json.dumps(s.inbox.get(self.agent_id, [])).encode(),
            "shared/notes.json": json.dumps(
                s.records.shared() if "publish_context" in self.ops else []
            ).encode(),
        }

    async def coordinate(self, name, args, call_id):
        if name not in self.ops:
            raise ValueError("Unavailable operation")
        if name == "read_team":
            return json.dumps(self.swarm.roster(self.agent_id))
        if name == "wait_for_agent":
            target = args["agent_id"]
            if target == self.agent_id or target not in self.swarm.agents:
                raise ValueError("Invalid peer")
            job = self.swarm.jobs.get(target)
            if job:
                await asyncio.wait([job], timeout=20)
            return self.swarm.get_agent(target)["status"]
        if name == "share_memory":
            memory = self.swarm.engines[self.agent_id].context.working
            if not args["excerpt"] or args["excerpt"] not in memory:
                raise ValueError("Expected an exact memory excerpt")
            name = "publish_context"
            args = dict(key=args["key"], text=args["excerpt"], revision=0)
        self.swarm.note(self.agent_id, "team." + name, args)
        return await self.team.execute(name, args, call_id)

    def file_op(self, name, args):
        files = self.swarm.files
        if name in ("list_files", "search_files"):
            hits = []
            for path in sorted(files):
                if not fnmatch.fnmatchcase(path, args["glob"] or "*"):
                    continue
                if name == "list_files":
                    hits.append(path)
                else:
                    for i, line in enumerate(files[path].decode(errors="replace").splitlines(), 1):
                        if args["pattern"] in line:
                            hits.append(f"{path}:{i}: {line}")
                            if len(hits) >= 500:
                                return "\n".join(hits)
            return "\n".join(hits)
        path = args["path"].removeprefix("/workspace/")
        text = files.get(path, b"").decode()
        if name == "read_file":
            start, count = args["start_line"] - 1, args["line_count"]
            if path not in files or start < 0 or not 1 <= count <= 800:
                raise ValueError("Missing file or invalid range")
            return "\n".join(text.splitlines()[start : start + count])
        if name == "write_file" and args["expected"] == text:
            value = args["content"]
        elif name == "replace_text" and args["old"] and text.count(args["old"]) == 1:
            value = text.replace(args["old"], args["new"])
        else:
            raise ValueError("Stale file or nonunique match")
        save(files, path, value.encode())
        self.swarm.snapshot(self.agent_id)
        return "Saved " + path

    async def execute(self, name, arguments, call_id):
        try:
            if name in self.ops:
                return await self.coordinate(name, arguments, call_id)
            s = self.swarm
            async with s.workspace_lock:
                engine = s.engines[self.agent_id]
                engine.check_action_instructions()
                if name != "run_command":
                    return self.file_op(name, arguments)
                context = {
                    "task.md": engine.context.protected_text.encode(),
                    "working.md": engine.context.working.encode(),
                    **s.private.get(self.agent_id, {}),
                }
                for path in engine.store.artifacts_dir.iterdir():
                    if path.is_file():
                        context["artifacts/" + path.name] = path.read_bytes()
                result = await run(
                    s.image,
                    s.files,
                    arguments["command"],
                    timeout=int(arguments["timeout"]),
                    context=context,
                    team=self.team_files(),
                    editable=self.editable,
                    collect=True,
                )
                if result["code"] == 124:
                    return "Command timed out. Changes discarded."
                engine.check_action_instructions()
                files = {k: base64.b64decode(v, validate=True) for k, v in result["files"].items()}
                workspace = {
                    k.removeprefix("/workspace/"): v
                    for k, v in files.items()
                    if k.startswith("/workspace/")
                }
                private = {
                    k.removeprefix("/context/"): v
                    for k, v in files.items()
                    if k.startswith("/context/scratch/")
                }
                validate(workspace)
                validate(private)
                s.private[self.agent_id] = private
                s.files = workspace
                s.snapshot(self.agent_id)
                outputs = [f"exit {result['code']}", result["output"]]
                changed = files.get("/context/working.md")
                if changed is not None and changed != context["working.md"]:
                    if not self.editable:
                        outputs.append("Working memory is read-only.")
                    else:
                        outputs.append(
                            await engine._edit_context(
                                dict(
                                    expected_revision=engine.context.revision,
                                    content=changed.decode(),
                                ),
                                call_id,
                            )
                        )
                requests = [
                    (k, v)
                    for k, v in sorted(files.items())
                    if k.startswith("/team/requests/") and k.endswith(".json")
                ]
            if len(requests) > 16:
                outputs.append("The host processes the first 16 requests only.")
            for i, (path, raw) in enumerate(requests[:16]):
                try:
                    args = json.loads(raw)
                    op = args.pop("op")
                    reply = await self.coordinate(op, args, f"{call_id}.{i}")
                    outputs.append(f"{PurePosixPath(path).name}: {reply}")
                except (TypeError, KeyError, ValueError, AttributeError, ToolRejectedError) as exc:
                    outputs.append(f"Rejected request: {exc}")
            return "\n".join(outputs)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ToolRejectedError(str(exc)) from exc
        except ToolRejectedError:
            raise
        except Exception as exc:
            self.swarm.fatal = str(exc)
            raise
