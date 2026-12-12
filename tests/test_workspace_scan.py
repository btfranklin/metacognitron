import os
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace

import pytest

from metacognitron.swarm import tools as workspace_tools
from metacognitron.swarm.settings import Settings
from metacognitron.swarm.tools import CodingTools


@pytest.fixture
def tools(tmp_path: Path) -> CodingTools:
    swarm = SimpleNamespace(
        settings=Settings(workspace=tmp_path, state_dir=tmp_path / "host-records"),
        pause_signals={},
        engines={},
        emit=lambda *args: None,
    )
    return CodingTools(swarm, "agent")


async def test_search_finds_a_match_after_the_read_file_limit(
    tmp_path: Path, tools: CodingTools,
) -> None:
    line = "x" * 100 + "\n"
    lines = workspace_tools.MAX_FILE_BYTES // len(line) + 1
    (tmp_path / "large.txt").write_text(line * lines + "needle beyond the read limit")

    result = await tools.execute("search_files", {"pattern": "needle", "glob": ""}, "search")

    assert result == f"large.txt:{lines + 1}:needle beyond the read limit"


async def test_search_reports_a_late_match_on_a_long_line(
    tmp_path: Path, tools: CodingTools,
) -> None:
    line = "x" * (64 * 1024 - 2) + "needle" + "y" * (64 * 1024)
    (tmp_path / "long.txt").write_text(line + "\n")

    result = await tools.execute("search_files", {"pattern": "needle", "glob": ""}, "search")

    assert result.startswith("long.txt:1:")
    assert "needle" in result
    assert "Line excerpt truncated" in result
    assert len(result) < 1700


@pytest.mark.parametrize("name", ["list_files", "search_files"])
async def test_workspace_scans_use_a_worker_thread(
    tmp_path: Path, tools: CodingTools, monkeypatch, name: str,
) -> None:
    (tmp_path / "text.txt").write_text("needle")
    caller = get_ident()
    scan_threads = []
    files = tools._files

    def observe_files(glob):
        scan_threads.append(get_ident())
        return files(glob)

    monkeypatch.setattr(tools, "_files", observe_files)
    await tools.execute(name, {"pattern": "needle", "glob": ""}, "scan")

    assert len(scan_threads) == 1 and scan_threads[0] != caller


async def test_scan_reports_both_file_and_match_caps(
    tmp_path: Path, tools: CodingTools, monkeypatch,
) -> None:
    monkeypatch.setattr(workspace_tools, "FILE_LIST_LIMIT", 2, raising=False)
    monkeypatch.setattr(workspace_tools, "SEARCH_MATCH_LIMIT", 2, raising=False)
    for name in ("c.txt", "a.txt", "b.txt"):
        (tmp_path / name).write_text("needle\nneedle\nneedle\n")

    listing = await tools.execute("list_files", {"glob": "*.txt"}, "list")
    result = await tools.execute("search_files", {"pattern": "needle", "glob": "*.txt"}, "search")

    assert listing.splitlines()[:2] == ["a.txt", "b.txt"]
    assert "File list limit reached" in listing
    assert result.splitlines()[:2] == ["a.txt:1:needle", "a.txt:2:needle"]
    assert "Match limit reached" in result
    assert "File list limit reached" in result


async def test_scan_skips_binary_files_and_excludes_protected_paths(
    tmp_path: Path, tools: CodingTools,
) -> None:
    (tmp_path / "text.txt").write_text("needle here")
    (tmp_path / "binary.txt").write_bytes(b"needle\x00binary\n")
    (tmp_path / "bad-utf8.txt").write_bytes(b"\x80needle\n")
    (tmp_path / ".env").write_text("needle")
    (tmp_path / "link.txt").symlink_to(tmp_path / ".env")
    (tmp_path / "host-records").mkdir()
    (tmp_path / "host-records" / "receipt.txt").write_text("needle")
    os.mkfifo(tmp_path / "pipe.txt")

    listing = await tools.execute("list_files", {"glob": ""}, "list")
    result = await tools.execute("search_files", {"pattern": "needle", "glob": ""}, "search")

    assert set(listing.splitlines()) == {"text.txt", "binary.txt", "bad-utf8.txt"}
    assert result.splitlines()[0] == "text.txt:1:needle here"
    assert "Skipped 2 files" in result
    assert "pipe.txt" not in result
