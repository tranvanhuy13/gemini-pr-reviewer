"""Bounded source snapshots for testcase generation; never execute PR code."""

import base64
import ast
import json
import re
import sys
import time
from pathlib import PurePosixPath
from typing import TypedDict
from urllib.parse import quote

import requests

MAX_FILES = 20
MAX_FILE_BYTES = 100_000
MAX_SOURCE_CHARS = 60_000


class SourceContext(TypedDict):
    files: dict[str, str]
    notes: list[str]


DEFAULT_PROJECT = {"working_directory": ".", "source_root": ".", "test_root": "tests"}


class ProjectConfigurationError(ValueError):
    pass


def get_project_settings(pr_info, headers, deadline):
    """Read only bounded declarative paths at the immutable PR head; never commands."""
    head = pr_info["head"]
    repo = (head.get("repo") or {}).get("full_name", "")
    sha = head["sha"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ProjectConfigurationError("Head repository or immutable SHA unavailable")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Project configuration time budget exhausted")
    url = f"https://api.github.com/repos/{repo}/contents/.gwen.json"
    with requests.get(url, headers=headers, params={"ref": sha}, timeout=min(4, remaining),
                      stream=True, allow_redirects=False) as response:
        if response.status_code == 404:
            return dict(DEFAULT_PROJECT)
        response.raise_for_status()
        if response.status_code != 200:
            raise ProjectConfigurationError("Unexpected project configuration response")
        raw = bytearray()
        for chunk in response.iter_content(4096):
            raw.extend(chunk)
            if len(raw) > 16_384 or time.monotonic() >= deadline:
                raise ProjectConfigurationError("Project configuration exceeds budget")
    try:
        item = json.loads(raw)
        if (item.get("type") != "file" or item.get("encoding") != "base64"
                or item.get("size", 0) > 8192 or item.get("target") or item.get("submodule_git_url")):
            raise ValueError("Expected bounded regular JSON file")
        content = base64.b64decode(item["content"].replace("\n", ""), validate=True)
        if len(content) > 8192:
            raise ValueError("Project configuration too large")
        return validate_project_settings(json.loads(content))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ProjectConfigurationError("Invalid .gwen.json testcase configuration") from exc


def validate_project_settings(config):
    if not isinstance(config, dict) or set(config) - {"testcase"}:
        raise ValueError("Only testcase configuration is supported")
    settings = config.get("testcase", {})
    if not isinstance(settings, dict) or set(settings) - set(DEFAULT_PROJECT):
        raise ValueError("Only working_directory, source_root and test_root are supported")
    cwd = settings.get("working_directory", ".")
    project = {"working_directory": cwd, "source_root": settings.get("source_root", cwd),
               "test_root": settings.get("test_root", "tests" if cwd == "." else f"{cwd}/tests")}
    for path in project.values():
        if (not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", path)
                or (path != "." and not safe_path(path))):
            raise ValueError("Project paths must be safe repository-relative paths")
    for key in ("source_root", "test_root"):
        if cwd != "." and project[key] != cwd and not project[key].startswith(cwd + "/"):
            raise ValueError("Source and test roots must be inside working_directory")
    if project["test_root"] in (".", cwd):
        raise ValueError("Use a dedicated test directory")
    return project


def safe_path(path: str) -> bool:
    return bool(path and len(path) < 512 and not any(c in path for c in "\\\x00\r\n:")
                and not path.startswith("/")
                and all(part not in ("", ".", "..") for part in path.split("/")))


def get_source_context(pr_info, files, headers, deadline, project=None) -> SourceContext:
    project = project or DEFAULT_PROJECT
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
    stems = {PurePosixPath(path).stem for path in candidates}
    # Discover related tests by module name, rather than reading an arbitrary sample.
    try:
        listing = read(project["test_root"])
        if isinstance(listing, list):
            candidates += [item["path"] for item in listing[:30]
                           if item.get("type") == "file" and any(
                               item.get("name") in (f"test_{stem}.py", f"{stem}_test.py") for stem in stems)]
            if any(item.get("name") == "conftest.py" for item in listing[:30]):
                candidates.append(project["test_root"] + "/conftest.py")
    except (requests.RequestException, ValueError, TimeoutError):
        result["notes"].append(f"{project['test_root']}/ listing unavailable; test conventions may be incomplete")
    # Conventional neighboring tests plus explicitly referenced local documentation.
    for path in list(candidates):
        if path.endswith(".py") and not PurePosixPath(path).name.startswith("test_"):
            candidates.append(str(PurePosixPath(path).with_name(f"test_{PurePosixPath(path).stem}.py")))
    description = (pr_info.get("body") or "")[:12_000]
    candidates += [match[1] for match in re.finditer(r"`([\w./-]+\.md)`", description) if safe_path(match[1])][:3]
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
            # Fetch direct local imports, never an unbounded import closure.
            if path.endswith(".py"):
                try:
                    tree = ast.parse(content)
                except (SyntaxError, ValueError, RecursionError):
                    continue
                if path in {file.get("filename") for file in files}:
                    lines = set(next((file.get("testcase_lines", []) for file in files if file.get("filename") == path), []))
                    targets: list[ast.AST] = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                               and any(node.lineno <= line <= (node.end_lineno or node.lineno) for line in lines)]
                    used_names = {child.id for node in (targets or [tree]) for child in ast.walk(node) if isinstance(child, ast.Name)}
                    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
                               and any((alias.asname or alias.name.split(".")[0]) in used_names for alias in node.names)]
                    for item in imports[:4]:
                        modules = [item.module or ""] if isinstance(item, ast.ImportFrom) else [alias.name for alias in item.names]
                        for module in modules[:2]:
                            if not module or module.split(".")[0] in sys.stdlib_module_names | {"pytest", "django", "requests"}:
                                continue
                            level = item.level if isinstance(item, ast.ImportFrom) else 0
                            parent = PurePosixPath(path).parent if level else PurePosixPath(project["source_root"])
                            for _ in range(max(0, level - 1)):
                                parent = parent.parent
                            dependency = str(parent / (module.replace(".", "/") + ".py"))
                            if safe_path(dependency):
                                candidates.append(dependency)
        except (requests.RequestException, ValueError, KeyError, UnicodeError, TimeoutError):
            result["notes"].append(f"Source unavailable: {path}")
    return result
