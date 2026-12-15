"""Run one bounded command in a fresh container without host mounts."""

import asyncio
import base64
import json
import subprocess
from pathlib import Path, PurePosixPath
from uuid import uuid4

IMAGE = "metacognitron-research"
ROOT = Path(__file__).parent
MAX_BYTES = 16 * 1024**2
Tree = dict[str, bytes]


def image_id() -> str:
    return subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE], text=True
    ).strip()


def validate(tree: Tree) -> None:
    if len(tree) > 4096 or sum(map(len, tree.values())) > MAX_BYTES:
        raise ValueError("File budget exceeded")
    folded: set[str] = set()
    for name in tree:
        path = PurePosixPath(name)
        if (
            not path.parts
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != name
            or len(name.encode()) > 768
            or any(len(part.encode()) > 255 for part in path.parts)
            or "\x00" in name
            or name.casefold() in folded
        ):
            raise ValueError("Invalid or conflicting file names")
        folded.add(name.casefold())
    if any(str(p).casefold() in folded for n in tree for p in PurePosixPath(n).parents):
        raise ValueError("A file cannot also be a directory")


def encode(tree: Tree) -> dict[str, str]:
    validate(tree)
    return {k: base64.b64encode(v).decode() for k, v in tree.items()}


def decode(data: dict[str, str]) -> Tree:
    tree = {k: base64.b64decode(v, validate=True) for k, v in data.items()}
    validate(tree)
    return tree


def read_tree(path: Path) -> Tree:
    files = {
        p.relative_to(path).as_posix(): p.read_bytes()
        for p in path.rglob("*")
        if p.is_file() and not p.is_symlink()
    }
    validate(files)
    return files


async def run(
    image: str,
    files: Tree,
    command: str,
    *,
    timeout: int = 60,
    context: Tree | None = None,
    team: Tree | None = None,
    editable: bool = False,
    collect: bool = False,
) -> dict:
    if not image.startswith("sha256:") or not 1 <= timeout <= 120:
        raise ValueError("Expected a local immutable image and a bounded timeout")
    spec = json.dumps(
        dict(
            command=command,
            timeout=timeout,
            collect=collect,
            team=bool(team),
            editable=editable,
            trees=[encode(t) for t in (files, context or {}, team or {})],
        )
    )
    name = "metacog-" + uuid4().hex
    args = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=96",
        "--memory=1g",
        "--memory-swap=1g",
        "--cpus=2",
        "--log-driver=none",
        "--ulimit",
        "fsize=33554432:33554432",
    ]
    for root in ("workspace", "context", "team", "tmp"):
        args.extend(["--tmpfs", f"/{root}:rw,nosuid,nodev,size=48m,uid=1000,gid=1000"])
    proc = await asyncio.create_subprocess_exec(*args, image, stdin=-1, stdout=-1, stderr=-1)
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(spec.encode()), timeout + 20)
    except BaseException:
        cleanup = await asyncio.create_subprocess_exec(
            "docker", "rm", "-f", name, stdout=-3, stderr=-3
        )
        await cleanup.wait()
        await proc.wait()
        raise
    if proc.returncode:
        raise RuntimeError("Container failure: " + stderr.decode(errors="replace")[-600:])
    result = json.loads(stdout)
    if result["error"]:
        raise ValueError(result["error"])
    return result
