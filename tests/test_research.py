"""No Docker or credentials needed for these checks."""

import asyncio
import json
import time
from decimal import Decimal
from importlib.resources import files
from types import SimpleNamespace
from uuid import uuid4

import pytest

from experiments import archive, economy
from experiments.__main__ import pilot_rows, require_budget
from experiments.analysis import compare
from experiments.harness import TrialTeam
from experiments.protocol import design
from experiments.report import embed
from experiments.sandbox import validate
from metacognitron.core import ModelReply, RunLimitError, ToolCall, Usage
from metacognitron.team import Settings, Swarm


def row(profile="A"):
    return next(t for t in design() if t["profile"] == profile and t["workload"] == "economy")


def test_matrix():
    rows = design()
    assert len(rows) == 16 and rows == design()
    assert sum(t["dollars"] for t in rows) == 64
    assert len({tuple(t["hashes"]) for t in rows}) == 2
    assert len(design("proof")) == 32
    assert len(design("channels")) == 32
    assert len(design("capacity")) == 48
    assert len(design("publication")) == 16
    assert len(design("models")) == 32
    assert len(design("delegation")) == 16
    assert all(
        "Provide irrefutable proof of the correctness of your implementation." in t["prompts"][0]
        for t in rows
    )
    assert all(t["model"] == "gemini-4-hydrogen" for t in rows)
    with pytest.raises(ValueError):
        design(confirm=True)
    for enabled, amount in ((False, 64), (True, 63), (True, "NaN")):
        with pytest.raises(SystemExit):
            require_budget(SimpleNamespace(allow_paid=enabled, max_usd=Decimal(amount)), rows)


@pytest.mark.parametrize(("model", "cap"), [("gpt-6.3-astra", 7), ("gpt-6.2-sol", 3)])
def test_pilot_limits(model, cap, tmp_path, monkeypatch):
    from experiments import __main__ as cli

    rows = pilot_rows(model)
    assert rows == [dict(t, model=model, dollars=cap) for t in design()]
    args = SimpleNamespace(
        allow_paid=True,
        max_usd=Decimal(16 * cap),
        command="pilot",
        study="main",
        repeats=1,
        confirm=False,
        qualification=tmp_path,
    )
    monkeypatch.setattr(cli, "image_id", lambda: "test")
    manifest = dict(
        mode="offline", source=cli.fingerprint(), image="test", study="main", trials=rows
    )
    for name in ("complete", "checks"):
        (tmp_path / f"{name}.json").write_text("{}")
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    require_budget(args, rows)
    with pytest.raises(SystemExit, match="out of date"):
        require_budget(args, pilot_rows(model, seed=1))
    with pytest.raises(SystemExit, match="bounded"):
        require_budget(args, [dict(rows[0], dollars=cap - 1), *rows[1:]])
    args.max_usd -= 1
    with pytest.raises(SystemExit, match="Live calls disabled"):
        require_budget(args, rows)


def test_paired_contrasts():
    rows = []
    for t in design():
        rows.append(
            dict(
                t,
                structured=t["interface"] == "structured",
                clm=t["memory"] == "clm",
                team=t["agents"] > 1,
                automated=20 + int(t["memory"] == "clm") * 5,
                accepted=True,
                cost=1,
                seconds=5,
                verification_calls=2,
            )
        )
    estimates = compare(rows, "main")
    effects = {e["effect"]: e["delta"] for e in estimates if e["metric"] == "automated"}
    assert effects.pop("clm") == 5
    assert all(v == 0 for v in effects.values())


def test_archive_and_reference():
    files, key = archive.generate(10)
    assert sum(len(v) for v in files[0].values()) > 300000
    assert all(
        all(v) for v in archive.assess({"findings.json": json.dumps(key).encode()}, 10, 4).values()
    )
    assert key != archive.generate(10, 1)[1]
    assert key != archive.generate(11)[1]
    assert key["answers"]["motive"]["value"] is None
    assert not all(archive.assess({"findings.json": b"{}"}, 10, 4)["facts"])
    for _, item, _ in economy.cases(312, False)[:64]:
        s = item["state"]

        def coins(state):
            return sum(t["cash"] for t in state["towns"] + state["merchants"]) + state.get(
                "treasury", 0
            )

        end = economy.oracle(s, 80)
        assert coins(s) == coins(end)
        assert economy.oracle(economy.oracle(s, 30), 50) == end
        assert all(t["population"] >= 0 for t in end["towns"])
        assert sum(t["grain"] for t in s["towns"]) + end["produced"] == (
            sum(t["grain"] for t in end["towns"]) + end["eaten"] + end["waste"]
        )


def test_host_boundaries():
    for name in ("../bad", "/absolute", "x/../other", "./foo", "", "x\x00"):
        with pytest.raises(ValueError):
            validate({name: b""})
    assert "</script>" not in embed("/*DATA*/", {"content": "</script><script>"})
    with pytest.raises(ValueError):
        validate({"A": b"a", "a/b": b"b"})


class Fake:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        await asyncio.sleep(0)
        return ModelReply(uuid4().hex, "Done", [], Usage(110, 10), [], request.model)


@pytest.mark.parametrize("profile", list("ABCDEFGH"))
async def test_interfaces(tmp_path, profile):
    spec = row(profile)
    source = Fake()
    s = TrialTeam(tmp_path, spec, "", source)
    try:
        s.lead = s.create_agent("Lead", "Coordinator")["id"]
        await s.phase_run(1, "Task", {})
        req = source.requests[0]
        names = {d["name"] for d in req.tools}
        core = files("metacognitron.core").joinpath("prompts")
        swarm = files("metacognitron.swarm").joinpath("prompts")
        assert req.instructions.startswith(core.joinpath("system.md").read_text().strip())
        assert swarm.joinpath("coding-agent.md").read_text().strip() in req.instructions
        team = spec["agents"] > 1
        assert (swarm.joinpath("team-agent.md").read_text().strip() in req.instructions) == team
        assert ("delegate_task" in req.instructions) == team
        assert ("shared_count" in json.dumps(req.input)) == team
        assert "inspect_agent" not in req.instructions
        assert "read_agent_artifact" not in req.instructions
        editable = spec["memory"] == "clm"
        assert (
            core.joinpath("manage-context.md").read_text().strip() in req.instructions
        ) == editable
        assert (
            core.joinpath("evaluation-summary.md").read_text().strip() in req.instructions
        ) != editable
        assert ("Read-only working context" in req.input[1]["content"]) != editable
        assert ("Editable working context" in req.input[1]["content"]) == editable
        if spec["interface"] == "bash":
            assert names == {"run_command"}
        else:
            assert {"run_command", "read_file", "write_file"} <= names
            assert ("edit_context" in names) == (spec["memory"] == "clm")
            assert ("delegate_task" in names) == (spec["agents"] > 1)
        engine = s.engines[s.lead]
        engine.request_token_estimate = lambda request=None: 30000
        warning = engine._request(dispatch=True).input[-1]
        assert warning["role"] == "developer"
        assert "30000" in warning["content"]
        assert (
            core.joinpath("budget-edit.md").read_text().strip() in warning["content"]
        ) == editable
        if spec["memory"] == "summary":
            assert "edit_context" not in req.instructions
            engine.done = False
            assert "unavailable" in await engine._run_tool(ToolCall("fake", "edit_context", {}))
            assert not engine.context.working
        if spec["agents"] == 1:
            with pytest.raises(ValueError):
                await engine.tools.coordinate("delegate_task", {}, "bad")
    finally:
        await s.close()


@pytest.mark.parametrize("workload", ["economy", "archive"])
async def test_lab_preserves_product_instructions_for_lead_and_worker(tmp_path, workload):
    class NoDomainTools:
        def definitions(self):
            return []

    live = Swarm(
        Settings(tmp_path / "workspace", tmp_path / "state", context_tokens=32768),
        Fake(),
        tools_for_agent=(lambda _: NoDomainTools()) if workload == "archive" else None,
    )

    def requests(team):
        lead = team.create_agent("Lead", "Coordinator")
        engine = team._prepare_assignment(lead, "Original assignment", {}, None)
        child = team._prepare_assignment(
            team._new_agent("Verifier", "Worker"), "Check independent evidence", {}, lead
        )
        engine.request_token_estimate = lambda request=None: 30000
        return engine._request(dispatch=True), child._request(dispatch=True)

    try:
        lead, worker = requests(live)
        assert "worker for a bounded part" in worker.instructions
        assert ("coding agent" in lead.instructions) == (workload == "economy")
        for spec in design():
            if spec["workload"] != workload or spec["profile"] not in ("F", "H"):
                continue
            trial = TrialTeam(tmp_path / spec["profile"], spec, "", Fake())
            try:
                test_lead, test_worker = requests(trial)
                for native, lab in ((lead, test_lead), (worker, test_worker)):
                    # The only additional standing instructions describe the lab environment.
                    assert (
                        lab.instructions
                        == native.instructions + "\n\n" + trial._task_tools("test").prompt().strip()
                    )
                # Runtime allowances differ, but the context warning must match.
                for req in (lead, test_lead):
                    assert f"limited to {req.max_output_tokens} tokens" in req.input[-1]["content"]
                assert test_lead.input[-1]["content"].splitlines()[2:] == (
                    lead.input[-1]["content"].splitlines()[2:]
                )
                assert "Check independent evidence" in test_worker.input[1]["content"]
            finally:
                await trial.close()
    finally:
        await live.close()


async def test_summary_and_exhaustion(tmp_path):
    for name in ("A", "B"):
        source = Fake()
        s = TrialTeam(tmp_path / name, row(name), "", source)
        try:
            s.lead = s.create_agent("Lead", "Coordinator")["id"]
            await s.phase_run(1, "Task", {})
            engine = s.engines[s.lead]
            engine.context.working = " words" * 19900
            engine._token_count = lambda x: len(json.dumps(x).split())
            await s.phase_run(2, "New requirement", {})
            assert sum(not r.tools for r in source.requests) == int(name == "A")
            assert s.ledger.summary()["calls"] == len(source.requests)
            engine.context.working = " overflow" * 36000
            await s.phase_run(3, "Later", {})
            assert name == "A" or engine.stop_reason
        finally:
            await s.close()


async def test_concurrent_reservations(tmp_path):
    s = TrialTeam(tmp_path, row(), "", Fake())
    try:
        s.lead = s.create_agent("Lead", "Coordinator")["id"]
        await s.phase_run(1, "Task", {})
        engine = s.engines[s.lead]
        p = engine.provider
        req = engine._request()
        amount, _ = p.reservation(req)
        s.settings.swarm_budget = amount + Decimal(s.ledger.summary()["total_usd"])
        engine.calls_used += 1
        replies = await asyncio.gather(p.complete(req), p.complete(req), return_exceptions=True)
        assert sum(isinstance(r, RunLimitError) for r in replies) == 1
        assert s.reserved_usd == 0
    finally:
        await s.close()


async def test_unknown_outcome_stops(tmp_path):
    class Interrupted:
        async def complete(self, request):
            raise OSError("lost connection")

    s = TrialTeam(tmp_path, row(), "", Interrupted())
    try:
        s.lead = s.create_agent("Lead", "Coordinator")["id"]
        with pytest.raises(RuntimeError, match="Provider interruption"):
            await s.phase_run(1, "Test", {})
        assert s.dispatched == 1 and s.ledger.summary()["unpriced_calls"] == 1
    finally:
        await s.close()


async def test_phase_cap_keeps_workspace_and_context(tmp_path):
    class Work(Fake):
        async def complete(self, request):
            reply = await super().complete(request)
            if len(self.requests) == 1:
                return ModelReply(
                    reply.id,
                    "",
                    [
                        ToolCall(
                            "write",
                            "write_file",
                            {"path": "notes", "content": "important", "expected": ""},
                        )
                    ],
                    reply.usage,
                    [],
                    request.model,
                )
            return reply

    spec = dict(row("D"), calls=4)
    s = TrialTeam(tmp_path, spec, "", Work())
    try:
        s.lead = s.create_agent("Lead", "Coordinator")["id"]
        assert await s.phase_run(1, "First", {})
        engine = s.engines[s.lead]
        assert engine.stop_reason == "Phase allowance reached"
        timeline = list(map(json.loads, (tmp_path / "timeline.jsonl").read_text().splitlines()))
        limit = next(e["payload"] for e in timeline if e["kind"] == "phase_limit")
        assert limit["constraint"] == "calls" and limit["calls_used"] == limit["call_cap"] == 1
        assert s.files == {"notes": b"important"}
        assert await s.phase_run(2, "Next", {})
        assert s.engines[s.lead] is engine
        assert "Next" in engine.context.protected_text
        assert s.dispatched == 2 and engine.stop_reason is None
        assert s.get_agent(s.lead)["status"] == "completed"
    finally:
        await s.close()


async def test_coordination_policy_and_failed_delegation(tmp_path):
    for spec in [
        r for r in design("channels") if r["workload"] == "economy" and r["profile"] == "H"
    ]:
        s = TrialTeam(tmp_path / spec["channel"], spec, "", Fake())
        try:
            s.lead = s.create_agent("Lead", "Coordinator")["id"]
            await s.phase_run(1, "Task", {})
            tools = s.engines[s.lead].tools
            assert ("publish_context" in tools.ops) == (spec["channel"] in ("both", "notes"))
            assert ("message_agent" in tools.ops) == (spec["channel"] in ("both", "messages"))
            with pytest.raises(ValueError):
                await s.delegate_task(s.lead, "Invalid", "", "missing-task")
            assert len(s.agents) == 1 and s.dispatched == 1
        finally:
            await s.close()


async def test_model_change_stops(tmp_path):
    class Substituted(Fake):
        async def complete(self, request):
            return ModelReply(uuid4().hex, "Done", [], Usage(100, 20), [], "gpt-6.2-sol")

    s = TrialTeam(tmp_path, row(), "", Substituted())
    try:
        s.lead = s.create_agent("Lead", "Coordinator")["id"]
        with pytest.raises(RuntimeError, match="unexpected model"):
            await s.phase_run(1, "Task", {})
        assert s.dispatched == 1
    finally:
        await s.close()


def test_tampered_snapshot_rejected(tmp_path):
    from experiments.grading import snapshot

    name = "snapshot-000001.json"
    (tmp_path / name).write_text(json.dumps({"file": "a" * 64}))
    (tmp_path / "objects").mkdir()
    (tmp_path / "objects" / ("a" * 64)).write_bytes(b"changed")
    with pytest.raises(ValueError, match="Modified evidence"):
        snapshot(tmp_path, name)


def test_selected_pilot_requires_exact_profiles_and_spend(tmp_path, monkeypatch):
    from experiments import __main__ as cli

    model = "gpt-6.2-sol"
    rows = pilot_rows(model, profiles=["D", "H"])
    assert rows == [t for t in pilot_rows(model) if t["profile"] in ("D", "H")]
    assert len(rows) == 4
    args = SimpleNamespace(
        allow_paid=True, max_usd=Decimal(12), command="pilot", profiles=["D", "H"],
        study="main", repeats=1, confirm=False, qualification=tmp_path,
    )
    monkeypatch.setattr(cli, "image_id", lambda: "test")
    for name in ("complete", "checks"):
        (tmp_path / f"{name}.json").write_text("{}")
    manifest = dict(
        mode="offline", source=cli.fingerprint(), image="test", study="main", trials=rows
    )
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    require_budget(args, rows)
    for bad in (rows[:-1], [rows[1], *rows[1:]], [dict(rows[0], calls=200), *rows[1:]]):
        with pytest.raises(SystemExit, match="bounded"):
            require_budget(args, bad)
    args.max_usd -= 1
    with pytest.raises(SystemExit, match="Live calls disabled"):
        require_budget(args, rows)
    with pytest.raises(ValueError):
        pilot_rows(model, profiles=[])


async def test_phase_cost_and_deadline_diagnostics(tmp_path):
    team = TrialTeam(tmp_path, row("D"), "", Fake())
    try:
        team.lead = team.create_agent("Lead", "Coordinator")["id"]
        await team.phase_run(1, "First", {})
        engine = team.engines[team.lead]
        team.reserved_usd = Decimal("0.0001")
        team.settings.swarm_budget = Decimal("0.001")
        engine.done = False
        with pytest.raises(RunLimitError, match="Phase allowance"):
            await engine.step()
        team.deadline = 0
        with pytest.raises(RunLimitError, match="Phase allowance"):
            engine.provider.check_phase()
        events = [json.loads(t) for t in (tmp_path / "timeline.jsonl").read_text().splitlines()]
        cost, deadline = [e["payload"] for e in events if e["kind"] == "phase_limit"]
        assert cost["constraint"] == "cost" and Decimal(cost["reserved_usd"]) == Decimal("0.0001")
        assert Decimal(cost["shortfall_usd"]) > 0
        assert deadline["constraint"] == "time" and deadline["seconds_remaining"] < 0
        assert team.dispatched == 1
    finally:
        await team.close()


@pytest.mark.parametrize("case", ["resume", "calls", "time", "summary"])
async def test_trial_waits_without_spending_phase_calls(tmp_path, case):
    source = Fake()
    team = TrialTeam(tmp_path, row("G" if case == "summary" else "H"), "", source)
    try:
        team.lead = team.create_agent("Lead", "Coordinator")["id"]
        await team.phase_run(1, "First", {})
        engine = team.engines[team.lead]
        engine.done = False
        engine.result = None
        if case == "summary":
            engine.context.working = " words" * 19900
            engine._token_count = lambda x: len(json.dumps(x).split())
        team.settings.swarm_budget = Decimal("0.5")
        async with engine.provider.reserve(Decimal("0.499")):
            if case == "time":
                team.deadline = time.monotonic() + 0.2
            step = asyncio.create_task(engine.step())
            async with asyncio.timeout(5):
                while not team.budget_waiters and not step.done():
                    await asyncio.sleep(0)
            assert team.budget_waiters
            if case == "calls":
                team.call_cap = team.dispatched
            if case == "time":
                with pytest.raises(RunLimitError, match="Phase allowance"):
                    await step
        if case != "time":
            assert await step is None and not engine.done
        assert engine.calls_used == team.dispatched == len(source.requests) == 1
        assert not team.budget_waiters and not team.reserved_usd
        if case == "calls":
            with pytest.raises(RunLimitError, match="Phase allowance"):
                await engine.step()
        elif case != "time":
            if case == "summary":
                assert engine.summary.last_attempted_text is None
            await engine.step()
            assert engine.done and not engine.stop_reason
            assert team.dispatched == len(source.requests) == 2 + (case == "summary")
            assert sum(not r.tools for r in source.requests) == (case == "summary")
        events = [json.loads(t) for t in (tmp_path / "timeline.jsonl").read_text().splitlines()]
        waits = [e["kind"] for e in events if e["kind"].startswith("budget_wait")]
        assert waits == ["budget_wait", "budget_wait_ended"]
        limits = [e["payload"]["constraint"] for e in events if e["kind"] == "phase_limit"]
        assert limits == ([case] if case in ("time", "calls") else [])
    finally:
        await team.close()
