"""Bounded, read-only context from GitHub Actions artifacts for a PR head."""

import io
import json
import time
import zipfile
from pathlib import PurePosixPath
from typing import Any, TypedDict
from urllib.parse import urlparse

import requests

MAX_ARCHIVE_BYTES = 2_000_000
MAX_TEXT_BYTES = 100_000
MAX_CONTEXT_CHARS = 16_000
TEXT_SUFFIXES = {".txt", ".md", ".log", ".json", ".xml", ".csv", ".yaml", ".yml", ".html", ".sarif"}


class ArtifactContext(TypedDict):
    reports: list[dict[str, Any]]
    notes: list[str]


def read_artifact_zip(content: bytes, budget: int) -> str:
    """Read UTF-8 reports in memory; never extract or execute artifact files."""
    chunks: list[str] = []
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        # Prefer the compact machine summary over verbose logs in the same ZIP.
        entries = sorted(archive.infolist(), key=lambda item: (
            not item.filename.endswith("00-summary.json"), item.filename,
        ))
        for info in entries[:30]:
            path = PurePosixPath(info.filename.replace("\\", "/"))
            if (info.is_dir() or path.is_absolute() or ".." in path.parts
                    or path.suffix.lower() not in TEXT_SUFFIXES
                    or info.file_size > MAX_TEXT_BYTES
                    or info.flag_bits & 1):
                continue
            # Also bound actual decompressed bytes, independent of ZIP metadata.
            with archive.open(info) as source:
                raw = source.read(MAX_TEXT_BYTES + 1)
            if len(raw) > MAX_TEXT_BYTES or b"\x00" in raw:
                continue
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            if path.name == "00-summary.json":
                try:
                    # Preserve a complete compact machine summary ahead of logs.
                    text = json.dumps(json.loads(text), ensure_ascii=False)
                except ValueError:
                    continue
            block = f"File: {info.filename}\n{text}\n"
            remaining = budget - sum(map(len, chunks))
            if remaining <= 0:
                break
            chunks.append(block[:remaining])
    return "".join(chunks)


def download_artifact(repo: str, artifact_id: int, headers: dict, timeout: float) -> bytes:
    """Exchange GitHub auth for a signed URL without forwarding the token."""
    deadline = time.monotonic() + timeout
    url = f"https://api.github.com/repos/{repo}/actions/artifacts/{artifact_id}/zip"
    with requests.get(url, headers=headers, allow_redirects=False, stream=True, timeout=timeout) as response:
        response.raise_for_status()
        if response.status_code != 302:
            raise ValueError("Expected a signed artifact download redirect")
        location = response.headers.get("Location", "")
    parsed = urlparse(location)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not (host.endswith(".blob.core.windows.net")
                    or host.endswith(".githubusercontent.com")
                    or host.endswith(".actions.githubusercontent.com"))):
        raise ValueError("Unsupported artifact download host")
    data = bytearray()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Artifact download time budget exhausted")
    with requests.get(location, allow_redirects=False, stream=True, timeout=remaining) as response:
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("Unexpected artifact download redirect")
        for chunk in response.iter_content(chunk_size=32_768):
            if time.monotonic() >= deadline:
                raise TimeoutError("Artifact download time budget exhausted")
            data.extend(chunk)
            if len(data) > MAX_ARCHIVE_BYTES:
                raise ValueError("Artifact download exceeds size limit")
    return bytes(data)


def get_artifact_context(repo: str, pr_info: dict, headers: dict, deadline: float | None = None) -> ArtifactContext:
    """Inspect a bounded set of runs for this exact head SHA; degrade gracefully."""
    result: ArtifactContext = {"reports": [], "notes": []}
    head = pr_info["head"]
    local_deadline = time.monotonic() + 20
    deadline = min(deadline, local_deadline) if deadline is not None else local_deadline

    def timeout():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Artifact context time budget exhausted")
        return min(5, remaining)

    try:
        response = requests.get(
            f"https://api.github.com/repos/{repo}/actions/runs", headers=headers,
            params={"head_sha": head["sha"], "per_page": 5, "status": "completed"},
            timeout=timeout(),
        )
        response.raise_for_status()
        runs = response.json().get("workflow_runs", [])
        used = 0
        inspected = 0
        for run in runs[:5]:
            if run.get("head_sha") != head["sha"]:
                continue
            expected_repo = (head.get("repo") or {}).get("id")
            if expected_repo and (run.get("head_repository") or {}).get("id") != expected_repo:
                continue
            response = requests.get(
                f"https://api.github.com/repos/{repo}/actions/runs/{int(run['id'])}/artifacts",
                headers=headers, params={"per_page": 10}, timeout=timeout(),
            )
            response.raise_for_status()
            artifacts = response.json().get("artifacts", [])[:10]
            artifacts.sort(key=lambda item: item.get("name") != "gwen-ci-context")
            for artifact in artifacts:
                if inspected >= 3 or used >= 12_000:
                    break
                if artifact.get("expired") or artifact.get("size_in_bytes", 0) > MAX_ARCHIVE_BYTES:
                    result["notes"].append("Skipped expired or oversized artifact")
                    continue
                inspected += 1
                try:
                    data = download_artifact(repo, int(artifact["id"]), headers, timeout())
                    text = read_artifact_zip(data, 12_000 - used)
                except (requests.RequestException, ValueError, zipfile.BadZipFile, RuntimeError, EOFError):
                    result["notes"].append("Could not read an artifact; review uses other available context")
                    continue
                if text:
                    used += len(text)
                    result["reports"].append({
                        "artifact": artifact.get("name", "report"),
                        "run_id": run["id"], "head_sha": head["sha"],
                        "conclusion": run.get("conclusion"), "text": text,
                    })
            if inspected >= 3 or used >= 12_000:
                break
        if not result["reports"]:
            result["notes"].append("No readable text artifacts found for the current PR head")
    except (requests.RequestException, ValueError, TimeoutError, KeyError):
        result["notes"].append(
            "Artifact context unavailable (permissions, network, or time budget); "
            "Actions: read permission may be required"
        )
    # Labels and filenames are also untrusted and count toward the prompt budget.
    encoded = json.dumps(result, ensure_ascii=False)
    if len(encoded) > MAX_CONTEXT_CHARS:
        return {"reports": [], "notes": ["Artifact context exceeded the total text budget"]}
    return result
