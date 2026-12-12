"""Bounded source excerpts for the live workbench."""

import re
from typing import Any
from urllib.parse import urlsplit


def search_sources(items: Any) -> list[dict[str, str]]:
    sources: dict[str, dict[str, str]] = {}
    if not isinstance(items, list):
        return []
    for item in items[:30]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or len(url) > 2000:
            continue
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                continue
            if parsed.username is not None or parsed.password is not None:
                continue
        except ValueError:
            continue
        title = item.get("title")
        sources[url] = {"url": url, "title": title[:300] if isinstance(title, str) else ""}
    return list(sources.values())


def urls(text: str) -> set[str]:
    return {value.rstrip(".,:;!?") for value in re.findall(r'https?://[^\s<>"`\]\)]+', text)}


def source_match(event: dict[str, Any], text: str) -> str | None:
    payload = event["payload"]
    if event["kind"] == "web.search":
        retained_urls = urls(text)
        for source in payload["citations"] + payload["sources"]:
            if source["url"] in retained_urls:
                return "url"
    elif event["kind"] == "tool.completed" and payload.get("tool") == "read_file":
        for line in payload["result"].splitlines():
            match = re.fullmatch(r"\d+: (.*)", line)
            excerpt = match[1].strip() if match else ""
            if len(excerpt) >= 18 and excerpt in text:
                return "exact_excerpt"
    return None
