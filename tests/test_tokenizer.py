"""Check preparation of the workbench tokenizer without network access."""

import hashlib

import httpx
import pytest

from metacognitron.core import tokenizer
from metacognitron.swarm.cli import prepare_tokenizer


def test_workbench_populates_cache_once(tmp_path, monkeypatch):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "cache"))
    data = b"verified tokenizer data"
    monkeypatch.setattr(tokenizer, "SHA256", hashlib.sha256(data).hexdigest())
    requests = []

    def fetch(url, timeout):
        requests.append(url)
        assert timeout > 0
        return httpx.Response(200, content=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fetch)
    assert not tokenizer.tokenizer_cached()
    assert not requests
    prepare_tokenizer()
    assert tokenizer.tokenizer_cached()
    prepare_tokenizer()
    assert requests == [tokenizer.URL]
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    prepare_tokenizer()
    assert not tokenizer.tokenizer_cached()
    assert requests == [tokenizer.URL]


@pytest.mark.parametrize("status", [200, 503])
def test_failed_or_corrupt_download_keeps_byte_fallback(tmp_path, monkeypatch, capsys, status):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))

    def fetch(url, timeout):
        return httpx.Response(status, content=b"bad data", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fetch)
    prepare_tokenizer()
    assert "Using byte counts" in capsys.readouterr().err
    assert not tokenizer.tokenizer_cached()
    assert not list(tmp_path.iterdir())
