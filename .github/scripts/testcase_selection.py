"""Deterministic CI normalization and whole-symbol context selection; no model calls."""

import ast
import json
import re
from pathlib import PurePosixPath
from typing import Any

from testcase_context import safe_path

MAX_CONTEXT_CHARS = 24_000
MAX_CANDIDATES = 3
MAX_CATALOG = 40
STATIC_TOOLS = {"ruff", "mypy", "pyright"}


def added_lines(patch):
    """Only actual added lines seed candidates; unchanged hunk context does not."""
    result = set()
    line = None
    for raw in (patch or "").splitlines():
        match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if match:
            line = int(match[1])
        elif line is not None and raw.startswith("+"):
            result.add(line)
            line += 1
        elif line is not None and not raw.startswith(("-", "\\")):
            line += 1
    return result


def compact_ci(artifacts, sha, repository):
    """Use only complete SHA/repository-bound JSON summaries, never raw logs as prompts."""
    result: dict[str, Any] = {"checks": [], "findings": [], "notes": []}
    seen = set()
    seen_tools = set()
    for report in artifacts.get("reports", [])[:3]:
        if report.get("head_sha") != sha or report.get("artifact") != "gwen-ci-context":
            continue
        text = report.get("text", "")
        try:
            # The artifact reader prefixes JSON with 'File: 00-summary.json'.
            start = text.index("{")
            summary, _ = json.JSONDecoder().raw_decode(text[start:])
            if (not isinstance(summary, dict) or summary.get("schema_version") != 1
                    or summary.get("head_sha") != sha or not repository
                    or summary.get("head_repository") != repository):
                raise ValueError("Summary identity does not match PR head")
            checks = summary.get("checks", [])
            findings = summary.get("findings", [])
            if not isinstance(checks, list) or not isinstance(findings, list):
                raise ValueError("Invalid checks or findings")
            failed_tools = set()
            for check in checks[:10]:
                if (not isinstance(check, dict) or check.get("tool") not in STATIC_TOOLS | {"unittest", "pytest"}
                        or check.get("status") not in {"passed", "failed", "error", "not_run"}
                        or check["tool"] in seen_tools):
                    continue
                seen_tools.add(check["tool"])
                entry = {"tool": check["tool"], "status": check["status"]}
                if entry not in result["checks"]:
                    result["checks"].append(entry)
                if check["status"] == "failed":
                    failed_tools.add(check["tool"])
            for finding in findings[:40]:
                if not isinstance(finding, dict):
                    continue
                path, line = finding.get("path"), finding.get("line")
                if (finding.get("tool") not in failed_tools & STATIC_TOOLS
                        or not isinstance(path, str) or not safe_path(path)
                        or type(line) is not int or line < 1
                        or finding.get("head_sha") != sha):
                    continue
                key = (path, line, str(finding.get("rule_id", ""))[:80])
                if key in seen or len(result["findings"]) >= 40:
                    continue
                seen.add(key)
                result["findings"].append({"path": path, "line": line, "tool": finding["tool"],
                                            "rule_id": key[2], "message": str(finding.get("message", ""))[:240]})
        except (ValueError, TypeError):
            result["notes"].append("Ignored malformed or mismatched CI summary")
    if not result["checks"]:
        result["notes"].append("No matching machine-readable CI summary; check status is unknown")
    truncated = False
    while result["findings"] and len(json.dumps(result, ensure_ascii=False)) > 6000:
        result["findings"].pop()
        truncated = True
    if truncated:
        result["notes"].append("Additional CI findings omitted by summary budget; omitted lines are not excluded")
    return result


def eligible_changes(files, ci):
    diagnosed = {(item["path"], item["line"]) for item in ci["findings"]}
    selected, excluded = [], 0
    for file in files:
        path = file.get("filename", "")
        if (not safe_path(path) or not path.endswith(".py") or file.get("status") == "removed"
                or is_test(path)):
            continue
        changed = added_lines(file.get("patch"))
        remaining = {line for line in changed if (path, line) not in diagnosed}
        excluded += len(changed) - len(remaining)
        if remaining:
            selected.append({**file, "testcase_lines": sorted(remaining)})
    return selected, excluded


def is_test(path):
    name = PurePosixPath(path).name
    return name.startswith("test_") or name.endswith("_test.py") or name in {"tests.py", "conftest.py"}


def focused_description(description, candidates, budget=4000):
    """Keep complete relevant paragraphs and the PR summary, never partial contracts."""
    paragraphs = description.split("\n\n")
    terms = {item["path"] for item in candidates} | {item["symbol"].split(".")[-1] for item in candidates}
    priorities = sorted(range(len(paragraphs)), key=lambda index: (
        not any(term in paragraphs[index] for term in terms), index != 0, index,
    ))
    selected, used = [], 0
    for index in priorities:
        size = len(paragraphs[index]) + 2
        if size <= budget - used:
            selected.append(index)
            used += size
    return "\n\n".join(paragraphs[index] for index in sorted(selected))


def symbol_index(content):
    tree = ast.parse(content)
    units: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            units[node.name] = node
            if isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        units[f"{node.name}.{child.name}"] = child
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    units[target.id] = node
    return tree, units


def bounds(node) -> tuple[int, int]:
    decorators = getattr(node, "decorator_list", [])
    return min([node.lineno] + [item.lineno for item in decorators]), node.end_lineno


class FocusedContext:
    def __init__(self, source, files, ci, budget=MAX_CONTEXT_CHARS):
        self.source = source["files"]
        self.notes = list(source["notes"])
        self.budget = budget
        self.fragments: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.index = {}
        self.trees = {}
        self.included = set()
        self.used = 0
        for path, content in self.source.items():
            if not path.endswith(".py"):
                continue
            try:
                self.trees[path], self.index[path] = symbol_index(content)
            except (SyntaxError, ValueError, RecursionError):
                self.notes.append(f"Cannot analyze Python syntax: {path}")
        # Include complete changed functions before dependencies or neighboring tests.
        for file in files:
            path = file["filename"]
            symbols = self.index.get(path, {})
            changed = set(file["testcase_lines"])
            targets = {}
            for line in sorted(changed):
                enclosing = [(name, node) for name, node in symbols.items()
                             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Assign, ast.AnnAssign))
                             and bounds(node)[0] <= line <= bounds(node)[1]]
                if enclosing:
                    name, node = min(enclosing, key=lambda item: bounds(item[1])[1] - bounds(item[1])[0])
                    targets[name] = node
            for name, node in targets.items():
                if len(self.candidates) >= MAX_CANDIDATES:
                    self.notes.append("Additional changed symbols deferred by candidate limit")
                    break
                if self.add(path, name):
                    start, end = bounds(node)
                    self.candidates.append({"path": path, "symbol": name, "start_line": start,
                                            "end_line": end, "changed_lines": sorted(changed & set(range(start, end + 1)))})
        for candidate in self.candidates:
            self.related(candidate["path"], candidate["symbol"])
        self.module_imports()
        self.ci = {**ci, "findings": [item for item in ci["findings"]
                                    if any(item["path"] == c["path"] for c in self.candidates)]}

    def add_range(self, path, start, end, symbol):
        key = (path, start, end)
        if key in self.included:
            return False
        if any(p == path and left <= start <= end <= right for p, left, right in self.included):
            return False
        text = "\n".join(self.source[path].splitlines()[start - 1:end])
        fragment = {"path": path, "symbol": symbol, "start_line": start, "end_line": end, "text": text}
        size = len(json.dumps(fragment, ensure_ascii=False))
        replaced = [item for item in self.fragments if item["path"] == path
                    and start <= item["start_line"] <= item["end_line"] <= end]
        reclaimed = sum(len(json.dumps(item, ensure_ascii=False)) for item in replaced)
        if size > self.budget - self.used + reclaimed:
            self.notes.append(f"Deferred complete symbol that exceeds context budget: {path}:{symbol}")
            return False
        for item in replaced:
            self.fragments.remove(item)
            self.included.discard((path, item["start_line"], item["end_line"]))
        self.fragments.append(fragment)
        self.included.add(key)
        self.used += size - reclaimed
        return True

    def add(self, path, name):
        node = self.index.get(path, {}).get(name)
        return bool(node is not None and self.add_range(path, *bounds(node), name))

    def related(self, path, name):
        node = self.index[path][name]
        referenced = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
        attributes = {child.attr for child in ast.walk(node) if isinstance(child, ast.Attribute)}
        if "." in name:
            self.class_context(path, name, attributes)
        tree = self.trees[path]
        for item in tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                aliases = {alias.asname or alias.name.split(".")[0] for alias in item.names}
                if referenced & aliases:
                    self.add_range(path, *bounds(item), "imports")
        # Direct same-file helpers/constants and callers; do not walk the whole call graph.
        for other, helper in self.index[path].items():
            if other != name and (other in referenced or (
                "." in name and other.startswith(name.split(".")[0] + ".")
                and other.split(".")[-1] in attributes
            )):
                self.add(path, other)
            if isinstance(helper, (ast.FunctionDef, ast.AsyncFunctionDef)) and other != name:
                names = {child.id for child in ast.walk(helper) if isinstance(child, ast.Name)}
                if name.split(".")[-1] in names:
                    self.add(path, other)
        for other_path, symbols in self.index.items():
            if other_path == path:
                continue
            if is_test(other_path):
                for test_name, test in symbols.items():
                    if not isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    names = {child.id for child in ast.walk(test) if isinstance(child, ast.Name)}
                    attrs = {child.attr for child in ast.walk(test) if isinstance(child, ast.Attribute)}
                    if name.split(".")[-1] in names | attrs:
                        self.add(other_path, test_name)
                        self._test_setup(other_path, test)
            else:
                for dependency in sorted((referenced | attributes) & symbols.keys()):
                    self.add(other_path, dependency)
        # Fixture definitions are small, relevant dependency context, never arbitrary tests.
        for fixture_path in self.index:
            if PurePosixPath(fixture_path).name == "conftest.py":
                for fixture in referenced & self.index[fixture_path].keys():
                    self.add(fixture_path, fixture)

    def _test_setup(self, path, test):
        for item in self.trees[path].body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                self.add_range(path, *bounds(item), "test imports")
        for argument in test.args.args:
            for fixture_path in self.index:
                if fixture_path == path or PurePosixPath(fixture_path).name == "conftest.py":
                    self.add(fixture_path, argument.arg)
        for name, node in self.index[path].items():
            if node is test and "." in name:
                self.class_context(path, name, {"setUp", "asyncSetUp", "setup_method"})

    def class_context(self, path, name, attributes):
        parent = self.index[path].get(name.split(".")[0])
        if not isinstance(parent, ast.ClassDef) or not parent.body:
            return
        self.add_range(path, bounds(parent)[0], parent.body[0].lineno - 1, "class header")
        for child in parent.body:
            if isinstance(child, (ast.Assign, ast.AnnAssign)):
                names = {node.id for node in ast.walk(child) if isinstance(node, ast.Name)}
                if names & attributes:
                    self.add_range(path, *bounds(child), "class attributes")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name in attributes or (child.name == "__init__" and attributes):
                    self.add(path, f"{parent.name}.{child.name}")

    def module_imports(self):
        for path, tree in self.trees.items():
            ranges = [(item["start_line"], item["end_line"]) for item in self.fragments if item["path"] == path]
            names = {child.id for node in self.index[path].values()
                     if any(left <= bounds(node)[0] <= bounds(node)[1] <= right for left, right in ranges)
                     for child in ast.walk(node) if isinstance(child, ast.Name)}
            for item in tree.body:
                if isinstance(item, (ast.Import, ast.ImportFrom)):
                    if names & {alias.asname or alias.name.split(".")[0] for alias in item.names}:
                        self.add_range(path, *bounds(item), "imports")

    def catalog(self):
        result: list[dict[str, str]] = []
        used = 0
        for path, symbols in self.index.items():
            for name, node in symbols.items():
                if len(name) > 120 or any(p == path and start <= bounds(node)[0] <= bounds(node)[1] <= end
                                          for p, start, end in self.included):
                    continue
                entry = {"path": path, "symbol": name}
                size = len(json.dumps(entry, ensure_ascii=False))
                if used + size > 4000 or len(result) >= MAX_CATALOG:
                    continue
                result.append(entry)
                used += size
        return result

    def expand(self, requests):
        allowed = {(item["path"], item["symbol"]) for item in self.catalog()}
        added = False
        for request in requests[:3]:
            key = (request.path, request.symbol)
            if key in allowed:
                if self.add(*key):
                    added = True
                    self.related(*key)
            else:
                self.notes.append("Ignored context request outside the supplied symbol catalog")
        self.module_imports()
        return added

    def validation_files(self):
        result: dict[str, list[str]] = {}
        for fragment in self.fragments:
            path = fragment["path"]
            result.setdefault(path, []).append(fragment["text"])
        return result

    def payload(self, sha, title, description):
        return {"head_sha": sha, "pr_title": title[:1000], "pr_description": description,
                "candidates": self.candidates, "source_context": {"fragments": self.fragments},
                "ci_context": self.ci, "available_context": self.catalog(),
                "notes": self.notes[:12]}
