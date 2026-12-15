"""Move bounded data across one disposable container boundary."""

import base64
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

os.umask(0o077)
spec = json.load(sys.stdin)
paths = ("/workspace", "/context", "/team")
for mount, entries in zip(paths, spec["trees"], strict=True):
    for name, value in entries.items():
        target = Path(mount, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(value))
        if mount != "/workspace" and not name.startswith("scratch/"):
            if name != "working.md" or not spec["editable"]:
                target.chmod(0o444)
for special in ("scratch", "artifacts"):
    Path("/context", special).mkdir(exist_ok=True)
if spec["team"]:
    Path("/team/requests").mkdir(parents=True, exist_ok=True)

for root in (Path("/context"), Path("/team")):
    for entry in root.iterdir():
        if entry.is_dir() and entry.name not in ("requests", "scratch"):
            entry.chmod(0o555)
    root.chmod(0o555)

with open("/tmp/transcript", "w+b") as out:
    try:
        code = subprocess.run(
            ["/bin/bash", "-c", spec["command"]],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            timeout=spec["timeout"],
            env={"HOME": "/tmp", "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "TZ": "UTC"},
        ).returncode
    except subprocess.TimeoutExpired:
        code = 124
    out.seek(0)
    log = out.read(1_048_576)
    if out.read(1):
        log += b"\n[Output limit reached.]"
result: dict[str, str] = {}
size = 0
error = ""
if spec["collect"] and code != 124:
    for prefix in ("/workspace", "/context/scratch", "/context/working.md", "/team/requests"):
        folder = Path(prefix)
        for path in [folder] if prefix.endswith(".md") else folder.rglob("*"):
            if not path.exists() or path.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
                continue
            data = path.read_bytes()
            size += len(data)
            if size > 16_777_216 or len(result) >= 4096:
                error = "File limit exceeded. Changes discarded."
                break
            result[str(path)] = base64.b64encode(data).decode()
        if error:
            break
print(json.dumps(dict(code=code, output=log.decode(errors="replace"), files=result, error=error)))
