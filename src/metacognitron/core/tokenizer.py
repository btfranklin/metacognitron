"""Locate and verify the local tokenizer data without network access."""

import hashlib
import os
import tempfile
from pathlib import Path

URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"


def cache_path() -> Path | None:
    directory = os.environ.get("TIKTOKEN_CACHE_DIR", os.environ.get("DATA_GYM_CACHE_DIR"))
    if directory == "":
        return None
    root = Path(directory) if directory else Path(tempfile.gettempdir()) / "data-gym-cache"
    return root / hashlib.sha1(URL.encode()).hexdigest()


def tokenizer_cached() -> bool:
    path = cache_path()
    return bool(path and path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == SHA256)
