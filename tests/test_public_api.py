from metacognitron import (
    Engine,
    ExpenseLedger,
    ModelReply,
    ModelRequest,
    RunStore,
    ToolCall,
    Usage,
)


async def test_host_cannot_dispatch_an_unadvertised_tool_and_can_resume_result(tmp_path):
    class Reader:
        def definitions(self):
            return [{"type": "function", "name": "read_note", "parameters": {"type": "object"}}]

        async def execute(self, name, arguments, call_id):
            assert name == "read_note"
            return "Use the November decision."

    class Provider:
        turns = 0

        async def complete(self, request: ModelRequest):
            self.turns += 1
            calls = []
            if self.turns == 1:
                calls = [ToolCall("a", "delete_note", {})]
            elif self.turns == 2:
                assert "rejected" in request.input[-1]["output"]
                calls = [ToolCall("b", "read_note", {})]
            else:
                assert "November" in request.input[-1]["output"]
            return ModelReply(str(self.turns), "November", calls, Usage(80, 5), [], request.model)

    provider = Provider()
    kwargs = dict(
        run_id="comparison",
        agent_id="reader",
        task="Find the current decision.",
        provider=provider,
        store=RunStore(tmp_path / "run"),
        ledger=ExpenseLedger(tmp_path / "expenses.jsonl"),
        tools=Reader(),
    )
    assert await Engine(**kwargs).run() == "November"
    assert await Engine.resume(**kwargs).run() == "November"
    assert provider.turns == 3
