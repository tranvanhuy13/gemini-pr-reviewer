"""Bounded source snapshots for testcase generation; never execute PR code."""

import base64
import json
import re
import time
from pathlib import PurePosixPath
from typing import TypedDict
from urllib.parse import quote

import requests

MAX_FILES = 20
MAX_FILE_BYTES = 100_000
MAX_SOURCE_CHARS = 60_000
CONFIG_FILES = ("pyproject.toml", "pytest.ini", "setup.cfg", "requirements.txt", "README.md")


class SourceContext(TypedDict):
    files: dict[str, str]
    notes: list[str]


def safe_path(path: str) -> bool:
    return bool(path and len(path) < 512 and not any(c in path for c in "\\\x00\r\n:")
                and not path.startswith("/")
                and all(part not in ("", ".", "..") for part in path.split("/")))


def get_source_context(pr_info, files, headers, deadline) -> SourceContext:
    head = pr_info["head"]
    repo = (head.get("repo") or {}).get("full_name", "")
    sha = head["sha"]
    result: SourceContext = {"files": {}, "notes": []}
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        result["notes"].append("Head repository or immutable SHA unavailable")
        return result
    stop = min(deadline, time.monotonic() + 25)

    def read(path):
        remaining = stop - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Source context time budget exhausted")
        url = f"https://api.github.com/repos/{repo}/contents/{quote(path, safe='/')}"
        with requests.get(url, headers=headers, params={"ref": sha},
                          timeout=min(4, remaining), stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("Unexpected contents response")
            raw = bytearray()
            for chunk in response.iter_content(16_384):
                raw.extend(chunk)
                if len(raw) > 200_000 or time.monotonic() >= stop:
                    raise ValueError("Contents response exceeds budget")
            return json.loads(raw)

    candidates = [f["filename"] for f in files if f.get("filename", "").endswith(".py")
                  and f.get("status") != "removed"]
    candidates += list(CONFIG_FILES)
    # Read a bounded sample of existing tests to discover fixtures/import conventions.
    try:
        listing = read("tests")
        if isinstance(listing, list):
            candidates += [item["path"] for item in listing[:30]
                           if item.get("type") == "file" and item.get("name", "").endswith(".py")]
    except (requests.RequestException, ValueError, TimeoutError):
        result["notes"].append("tests/ listing unavailable; test conventions may be incomplete")
    used = 0
    seen: set[str] = set()
    for path in candidates:
        if len(seen) >= MAX_FILES or used >= MAX_SOURCE_CHARS or time.monotonic() >= stop:
            result["notes"].append("Source context truncated by file, size or time limit")
            break
        if path in seen or not safe_path(path):
            continue
        seen.add(path)
        try:
            item = read(path)
            if (not isinstance(item, dict) or item.get("type") != "file"
                    or item.get("encoding") != "base64" or item.get("size", 0) > MAX_FILE_BYTES
                    or item.get("submodule_git_url") or item.get("target")):
                raise ValueError("Not a bounded regular text file")
            raw = base64.b64decode(item["content"].replace("\n", ""), validate=True)
            if len(raw) > MAX_FILE_BYTES or b"\x00" in raw:
                raise ValueError("Binary or oversized source")
            content = raw.decode("utf-8-sig")
            if len(content) > MAX_SOURCE_CHARS - used:
                result["notes"].append(f"Skipped oversized context: {path}")
                continue
            result["files"][path] = content
            used += len(content)
            # Follow local top-level imports only, within the same request budget.
            if path.endswith(".py"):
                for match in re.finditer(r"^(?:from|import) ([A-Za-z_]\w*)(?:\s|\.|$)", content, re.M):
                    candidates.append(str(PurePosixPath(path).parent / (match[1] + ".py")))
        except (requests.RequestException, ValueError, KeyError, UnicodeError, TimeoutError):
            result["notes"].append(f"Source unavailable: {path}")
    return result
