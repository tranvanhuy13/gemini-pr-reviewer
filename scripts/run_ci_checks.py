"""Run deterministic checks and emit bounded, SHA-bound CI context for Gwen."""

import json
import io
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "ci-reports"
CHECKS = (
    ("ruff", [sys.executable, "-m", "ruff", "check", ".", "--output-format", "json"]),
    ("mypy", [sys.executable, "-m", "mypy", "--show-error-codes", "--no-pretty"]),
    ("unittest", [sys.executable, "-m", "unittest", "discover", "-s", "tests"]),
)


def normalize_findings(tool, output):
    if tool == "ruff":
        try:
            return [{"tool": tool, "rule_id": item["code"],
                     "path": Path(item["filename"]).resolve().relative_to(ROOT).as_posix(),
                     "line": item["location"]["row"], "message": item["message"]}
                    for item in json.loads(output)[:40]]
        except (ValueError, KeyError, TypeError):
            return []
    if tool == "mypy":
        findings = []
        for line in output.splitlines():
            match = re.match(r"(.+?):(\d+): error: (.+?)\s+\[([^]]+)\]$", line)
            if match:
                findings.append({"tool": tool, "rule_id": match[4], "path": match[1],
                                 "line": int(match[2]), "message": match[3]})
        return findings[:40]
    return []


def main():
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    REPORTS.mkdir(exist_ok=True)
    sha = os.getenv("CI_HEAD_SHA") or subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    report: dict[str, Any] = {"schema_version": 1, "head_sha": sha,
              "head_repository": os.getenv("CI_HEAD_REPOSITORY", ""),
              "checks": [], "findings": []}
    failed = False
    for tool, command in CHECKS:
        try:
            completed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=180,
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            output = completed.stdout + completed.stderr
            code = completed.returncode
            status = "passed" if code == 0 else "failed"
        except (subprocess.TimeoutExpired, OSError) as exc:
            output, code, status = str(exc), None, "error"
        (REPORTS / f"{tool}.log").write_text(output[:32_000], encoding="utf-8")
        findings = normalize_findings(tool, output)
        report["findings"].extend({**item, "head_sha": sha} for item in findings)
        report["checks"].append({"tool": tool, "status": status, "exit_code": code,
                                 "log": f"{tool}.log", "output_truncated": len(output) > 32_000})
        print(f"{tool}: {status}")
        if status != "passed":
            print(output[:4000])
        failed |= status != "passed"
    # Keep the summary first in the artifact and small enough for existing context budgets.
    while len(json.dumps(report, ensure_ascii=False)) > 10_000 and report["findings"]:
        report["findings"].pop()
        report["findings_truncated"] = True
    (REPORTS / "00-summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
