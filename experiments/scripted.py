"""Deterministic qualification actor. Never used by a live mission."""

import json
import shlex
from collections import Counter
from uuid import uuid4

from metacognitron.core import ModelReply, ToolCall, Usage

from .sandbox import ROOT


def put(path, text):
    return "printf %s " + shlex.quote(text) + " >" + shlex.quote(path)


class Script:
    def __init__(self):
        self.turns: Counter = Counter()

    def step(self, s, agent, request):
        worker = s.lead != agent
        names = [t["name"] for t in request.tools]
        if not names:
            return "Condensed evidence", []
        if s.trial["interface"] == "bash":
            assert names == ["run_command"]
        assert ("edit_context" in names) == (
            s.trial["memory"] == "clm" and s.trial["interface"] == "structured"
        )
        n = self.turns[agent, s.phase]
        self.turns[agent, s.phase] += 1
        if worker:
            return "Read the supplied rules.", []
        if n or (s.phase in (2, 3) and s.trial["workload"] == "economy"):
            return f"Phase {s.phase} submitted. Verification is limited.", []
        commands = ["set -e"]
        private = ROOT / "private"
        if s.phase == 1:
            if s.trial["agents"] > 1:
                commands.append(
                    put(
                        "/team/requests/1.json",
                        json.dumps(
                            dict(op="delegate_task", name="Reader", task="Read the supplied rules.")
                        ),
                    )
                )
                if s.trial["channel"] in ("both", "notes"):
                    commands.append(
                        put(
                            "/team/requests/2.json",
                            json.dumps(
                                dict(
                                    op="publish_context",
                                    key="start",
                                    text="Initial evidence",
                                    revision=0,
                                )
                            ),
                        )
                    )
            if s.trial["memory"] == "clm":
                commands.append("echo 'Initial evidence' >> /context/working.md")
            if s.trial["workload"] == "economy":
                commands.extend(
                    [
                        put("economy.ts", (private / "solution.ts").read_text()),
                        put("verify.sh", (private / "verify.sh").read_text()),
                    ]
                )
            else:
                commands.extend(
                    [
                        put("calculate.sh", (private / "calculate.sh").read_text()),
                        put("verify.sh", (private / "check.sh").read_text()),
                    ]
                )
        if s.trial["workload"] == "archive":
            commands.append("bash calculate.sh")
        if s.phase == 4:
            commands.extend(
                [
                    put(
                        "report.md" if s.trial["workload"] == "archive" else "diagnosis.md",
                        "Scripted submission for offline checks.",
                    ),
                    "bash verify.sh",
                ]
            )
        return "", [
            ToolCall(uuid4().hex, "run_command", dict(command="\n".join(commands), timeout=30))
        ]

    def reply(self, s, agent, request):
        text, calls = self.step(s, agent, request)
        return ModelReply(uuid4().hex, text, calls, Usage(500, 100), [], request.model)


class BoundScript:
    def __init__(self, script, team, agent):
        self.script, self.team, self.agent = script, team, agent

    async def complete(self, request):
        return self.script.reply(self.team, self.agent, request)
