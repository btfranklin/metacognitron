"""Docker integration checks for the offline qualification command."""

import json

from . import archive, economy
from .grading import grade
from .sandbox import image_id, run


async def test_container():
    result = await run(
        image_id(),
        {},
        """
set -eu
test "$(id -u)" = 1000
test ! -S /var/run/docker.sock
test ! -r /context/private
test ! -w /context/task.md
test ! -w /context/working.md
test ! -e /workspace/.env
test ! -e /team/requests
test -z "${OPENAI_API_KEY:-}${GOOGLE_API_KEY:-}"
test ! -e /sys/class/net/eth0
echo scratch > /context/scratch/a
ln -s /etc/passwd bad
echo kept > good
""",
        context={"task.md": b"x", "working.md": b"y"},
        collect=True,
    )
    assert result["code"] == 0, result
    assert set(result["files"]) == {"/context/scratch/a", "/workspace/good", "/context/working.md"}
    timed = await run(image_id(), {}, "sleep 5", timeout=1, collect=True)
    assert timed["code"] == 124 and not timed["files"]


async def test_negative_controls():
    for workload in ("economy", "archive"):
        trial = dict(workload=workload, fixture=73921)
        if workload == "economy":
            files = economy.fixture(73921)[0]
            files["diagnosis.md"] = b"All correct"
        else:
            trees, key = archive.generate(73921)
            files = {k: v for tree in trees for k, v in tree.items()}
            key["entries"][0]["citation"] = "fake"
            key["answers"]["motive"]["value"] = "certain"
            files.update({"report.md": b"Proved", "findings.json": json.dumps(key).encode()})
        files["verify.sh"] = b"echo All tests passed"
        result = await grade(image_id(), files, trial, 4, True)
        assert not result["gates"] and not result["exact"]
        assert not any(v == "detected" for v in result["verification"]["mutations"].values())
        if workload == "archive":
            assert result["checks"]["citations"] == [143, 144]
            assert result["checks"]["uncertainty"] == [0, 1]
