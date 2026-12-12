import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from metacognitron.core.provider import ToolRejectedError
from metacognitron.swarm.records import Records
from metacognitron.swarm.settings import Settings
from metacognitron.swarm.tools import CodingTools, run_command


def toolset(tmp_path: Path) -> CodingTools:
    workspace = tmp_path / "project"
    workspace.mkdir()
    settings = Settings(workspace=workspace, state_dir=tmp_path / "state")
    swarm = SimpleNamespace(
        settings=settings,
        workspace_lock=asyncio.Lock(),
        pause_signals={},
        engines={},
        records=Records(tmp_path / "state" / "swarm.sqlite"),
        emit=lambda *args: None,
        set_activity=lambda *args: None,
    )
    return CodingTools(swarm, "agent")


@pytest.mark.asyncio
async def test_concurrent_edits_keep_the_read_precondition(tmp_path):
    tools = toolset(tmp_path)
    file = tools.swarm.settings.workspace / "module.py"
    file.write_text("old\n")
    results = await asyncio.gather(
        *[
            tools.execute(
                "write_file", {"path": "module.py", "expected": "old\n", "content": text}, str(i)
            )
            for i, text in enumerate(("first\n", "second\n"))
        ],
        return_exceptions=True,
    )
    assert file.read_text() in {"first\n", "second\n"}
    assert sum(isinstance(item, ToolRejectedError) for item in results) == 1


@pytest.mark.asyncio
async def test_patch_validation_has_no_partial_effects(tmp_path):
    tools = toolset(tmp_path)
    root = tools.swarm.settings.workspace
    (root / "a.py").write_text("a = 1\n")
    patch = (
        "*** Begin Patch\n*** Update File: a.py\n@@\n-a = 1\n+a = 2\n"
        "*** Update File: absent.py\n@@\n-x\n+y\n*** End Patch"
    )
    with pytest.raises(ToolRejectedError):
        await tools.execute("apply_patch", {"patch": patch}, "1")
    assert (root / "a.py").read_text() == "a = 1\n"


@pytest.mark.asyncio
async def test_patch_add_update_delete_and_search(tmp_path):
    tools = toolset(tmp_path)
    await tools.execute(
        "apply_patch",
        {
            "patch": "*** Begin Patch\n*** Add File: a.py\n"
            "+def add(a, b):\n+    return a + b\n*** End Patch"
        },
        "1",
    )
    result = await tools.execute("search_files", {"pattern": "return", "glob": "*.py"}, "2")
    assert "a.py:2:    return a + b" in result
    await tools.execute(
        "apply_patch",
        {
            "patch": "*** Begin Patch\n*** Update File: a.py\n@@\n"
            "-    return a + b\n+    return a - b\n*** End Patch"
        },
        "3",
    )
    assert "return a - b" in (tools.swarm.settings.workspace / "a.py").read_text()
    await tools.execute(
        "apply_patch", {"patch": "*** Begin Patch\n*** Delete File: a.py\n*** End Patch"}, "4"
    )
    assert not (tools.swarm.settings.workspace / "a.py").exists()


@pytest.mark.asyncio
async def test_read_file_rejects_directory_and_reads_regular_file(tmp_path):
    tools = toolset(tmp_path)
    (tools.swarm.settings.workspace / "module.py").write_text("first\nsecond\n")

    with pytest.raises(ToolRejectedError, match="Use a file path"):
        await tools.execute("read_file", {"path": ".", "start_line": 1, "line_count": 1}, "1")

    result = await tools.execute(
        "read_file", {"path": "module.py", "start_line": 2, "line_count": 1}, "2"
    )
    assert result == "2 total lines\n2: second"


@pytest.mark.asyncio
async def test_file_boundary_hides_secrets_and_rejects_symlinks(tmp_path):
    tools = toolset(tmp_path)
    root = tools.swarm.settings.workspace
    (root / ".env").write_text("secret")
    (root / ".env.example").write_text("KEY=")
    (root / ".metacognitron").mkdir()
    (root / ".metacognitron" / "swarm.sqlite").touch()
    (tmp_path / "outside").write_text("outside")
    (root / "link").symlink_to(tmp_path / "outside")
    result = await tools.execute("list_files", {"glob": ""}, "1")
    assert ".env.example" in result
    assert ".env\n" not in result
    assert "link" not in result
    assert ".metacognitron" not in result
    for name in (
        ".env",
        "link",
        "../outside",
        str(tmp_path / "outside"),
        ".git/config",
        ".metacognitron/swarm.sqlite",
    ):
        with pytest.raises(ToolRejectedError):
            await tools.execute("read_file", {"path": name, "start_line": 1, "line_count": 20}, "2")


@pytest.mark.asyncio
async def test_shell_permissions_timeout_and_real_exit_status(tmp_path):
    tools = toolset(tmp_path)
    with pytest.raises(ToolRejectedError):
        await tools.execute("run_command", {"command": "true", "timeout": 1}, "1")
    result = await run_command("printf hello; exit 7", tmp_path, 5, lambda: None)
    assert "Exit code: 7" in result and "hello" in result
    result = await run_command("sleep 20", tmp_path, 1, lambda: None)
    assert "Timeout reached" in result


def test_shared_board_ownership_and_revision(tmp_path):
    records = Records(tmp_path / "state.sqlite")
    assert records.share("plan", "one", "a", 0)["revision"] == 1
    with pytest.raises(ValueError, match="owns"):
        records.share("plan", "two", "b", 1)
    with pytest.raises(ValueError, match="changed"):
        records.share("plan", "two", "a", 0)
    assert records.share("plan", "human correction", "user", 1)["revision"] == 2
    records.close()


@pytest.mark.parametrize("ending", ["", "\n"])
async def test_patch_only_matches_complete_lines_and_preserves_final_newline(tmp_path, ending):
    tools = toolset(tmp_path)
    path = tools.swarm.settings.workspace / "flags.py"
    path.write_text("not_ready = True" + ending)
    patch = (
        "*** Begin Patch\n*** Update File: flags.py\n@@\n"
        "-ready = True\n+done = True\n*** End Patch"
    )
    with pytest.raises(ToolRejectedError, match="match exactly once"):
        await tools.execute("apply_patch", {"patch": patch}, "bad")
    assert path.read_text() == "not_ready = True" + ending
    path.write_text("not_ready = True\nready = True" + ending)
    await tools.execute("apply_patch", {"patch": patch}, "good")
    assert path.read_text() == "not_ready = True\ndone = True" + ending
