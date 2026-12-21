import json
import os
import re
import sys
from typing import Literal

import requests
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field

GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen")
MAX_DIFF_CHARS = 120_000
ALLOWED_FREE_MODELS = frozenset({
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
})
MAX_EST_INPUT_TOKENS = 40_000
MAX_OUTPUT_TOKENS = 4_096


class ReviewComment(BaseModel):
    path: str = Field(description="Đường dẫn file tương đối trong repo")
    line: int = Field(description="Số dòng mới (RIGHT side) kết thúc nhận xét trong diff")
    start_line: int | None = Field(
        default=None,
        description="Số dòng mới bắt đầu (chỉ truyền khi sửa nhiều dòng, và phải nhỏ hơn line)",
    )
    body: str = Field(
        description="Giải thích ngắn gọn vấn đề và bắt buộc kèm khối ```suggestion ... ``` để sửa code"
    )
    severity: Literal["BLOCKER", "SUGGESTION"] = Field(
        description="BLOCKER cho lỗi nghiêm trọng/bảo mật/crash, SUGGESTION cho cải tiến"
    )


class ReviewResult(BaseModel):
    summary: str = Field(default="Hoàn tất review code tự động.", description="Tóm tắt ngắn gọn")
    comments: list[ReviewComment] = Field(default_factory=list)


SYSTEM_PROMPT = """Bạn là Senior Software Engineer đang review Pull Request.
Nhiệm vụ của bạn là phân tích diff được cung cấp (mỗi dòng code mới đã được đánh nhãn dạng [L12] ở đầu dòng).

Hãy trả về KẾT QUẢ DUY NHẤT dưới dạng JSON thuần (không bọc ```json hay text thừa bên ngoài) theo đúng cấu trúc:
{
  "summary": "Tóm tắt ngắn gọn chất lượng PR",
  "comments": [
    {
      "path": "duong/dan/file.py",
      "line": 42,
      "start_line": 40,
      "body": "Giải thích ngắn gọn vấn đề...\n\n```suggestion\n<đoạn code thay thế chính xác>\n```",
      "severity": "BLOCKER"
    }
  ]
}

Quy tắc bắt buộc:
1. Chỉ nhận xét các dòng có nhãn số dòng [L...] trong diff (ưu tiên dòng thêm mới `+` hoặc dòng ngữ cảnh liền kề).
2. `path` phải khớp chính xác đường dẫn file trong diff.
3. `line` là số nguyên tương ứng nhãn [L...]. Chỉ thêm `start_line` khi thay thế nhiều dòng liên tiếp (phải thỏa `start_line < line` và cùng nằm trong một hunk).
4. Trong `body`, giải thích ngắn gọn vấn đề và BẮT BUỘC dùng cú pháp GitHub suggestion block để người dùng bấm "Commit suggestion":

```suggestion
<đoạn code đã sửa thay thế đúng cho dòng đó (hoặc dải từ start_line đến line), giữ nguyên indentation>
```

- Phải có một dòng trống (\n\n) trước ```suggestion, đặt ``` đóng trên dòng riêng, và giữ nguyên chính xác số khoảng trắng thụt lề (indentation) của từng dòng code trong block suggestion giống hệt file gốc.
5. Đặt `severity` là `"BLOCKER"` cho bug nghiêm trọng, lỗ hổng bảo mật, lỗi logic/crash; `"SUGGESTION"` cho tối ưu, readability, style.
6. Không nhận xét vụn vặt nếu code đã ổn; nếu không có vấn đề gì thì trả `"comments": []`.
"""


def github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def get_pr_info(repo: str, pr_number: str, headers: dict[str, str]) -> dict:
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}"
    resp = requests.get(url, headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.json()


def get_pr_files(repo: str, pr_number: str, headers: dict[str, str]) -> list[dict]:
    files: list[dict] = []
    page = 1
    while True:
        url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/files"
        resp = requests.get(url, headers=headers, params={"per_page": 100, "page": page}, timeout=30)
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        files.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return files


def parse_and_annotate_patch(patch: str) -> tuple[str, list[set[int]]]:
    """Đánh nhãn số dòng mới [L<num>] và lưu danh sách dòng hợp lệ theo từng hunk."""
    hunk_header_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
    annotated_lines: list[str] = []
    hunks_right_lines: list[set[int]] = []
    current_hunk: set[int] | None = None
    new_line = 0

    for raw_line in patch.splitlines():
        match = hunk_header_re.match(raw_line)
        if match:
            new_line = int(match.group(1))
            current_hunk = set()
            hunks_right_lines.append(current_hunk)
            annotated_lines.append(raw_line)
            continue

        if raw_line.startswith("+"):
            annotated_lines.append(f"[L{new_line}] {raw_line}")
            if current_hunk is not None:
                current_hunk.add(new_line)
            new_line += 1
        elif raw_line.startswith("-"):
            annotated_lines.append(f"[DEL] {raw_line}")
        else:
            annotated_lines.append(f"[L{new_line}] {raw_line}")
            if current_hunk is not None:
                current_hunk.add(new_line)
            new_line += 1

    return "\n".join(annotated_lines), hunks_right_lines


def build_diff_payload(files: list[dict]) -> tuple[str, dict[str, list[set[int]]]]:
    chunks: list[str] = []
    valid_hunks_by_file: dict[str, list[set[int]]] = {}
    total_chars = 0

    for f in files:
        filename = f.get("filename")
        patch = f.get("patch")
        if not filename or not patch:
            continue

        annotated, hunks = parse_and_annotate_patch(patch)
        block = f"### File: {filename} (status: {f.get('status')})\n{annotated}\n"
        if total_chars + len(block) > MAX_DIFF_CHARS:
            chunks.append(f"### [Đã lược bớt phần còn lại do vượt giới hạn {MAX_DIFF_CHARS} ký tự]")
            break

        chunks.append(block)
        valid_hunks_by_file[filename] = hunks
        total_chars += len(block)

    return "\n".join(chunks), valid_hunks_by_file


def strip_markdown_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def enforce_zero_cost_guard(model: str, diff_text: str) -> None:
    if model not in ALLOWED_FREE_MODELS:
        print(
            f"[COST_GUARD] Model '{model}' không nằm trong danh sách miễn phí được phép: "
            f"{sorted(ALLOWED_FREE_MODELS)}. Dừng an toàn.",
            file=sys.stderr,
        )
        sys.exit(0)

    est_input_tokens = len(diff_text) // 3
    if est_input_tokens > MAX_EST_INPUT_TOKENS:
        print(
            f"[COST_GUARD] Ước tính input tokens ({est_input_tokens}) vượt giới hạn "
            f"{MAX_EST_INPUT_TOKENS}. Dừng an toàn.",
            file=sys.stderr,
        )
        sys.exit(0)


def call_gemini_review(api_key: str, pr_title: str, pr_body: str, diff_text: str) -> ReviewResult:
    enforce_zero_cost_guard(GEMINI_MODEL, diff_text)

    client = genai.Client(api_key=api_key)
    user_prompt = (
        f"PR Title: {pr_title}\n"
        f"PR Description: {pr_body or '(Không có mô tả)'}\n\n"
        f"Diff:\n{diff_text}"
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.2,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                response_mime_type="application/json",
                response_schema=ReviewResult,
            ),
        )
    except errors.ClientError as exc:
        if exc.code == 429:
            print(
                f"[COST_GUARD] Nhận lỗi 429 (rate limit/quota) từ Gemini API: {exc}. Dừng an toàn.",
                file=sys.stderr,
            )
            sys.exit(0)
        raise

    raw_text = strip_markdown_fences(response.text or "{}")
    data = json.loads(raw_text)
    return ReviewResult.model_validate(data)


def is_valid_inline_range(
    path: str,
    line: int,
    start_line: int | None,
    valid_hunks_by_file: dict[str, list[set[int]]],
) -> bool:
    hunks = valid_hunks_by_file.get(path)
    if not hunks:
        return False

    if start_line is None:
        return any(line in hunk for hunk in hunks)

    if start_line >= line:
        return False

    return any(
        all(ln in hunk for ln in range(start_line, line + 1))
        for hunk in hunks
    )


def format_fallback_comment(c: ReviewComment) -> str:
    line_info = f"L{c.start_line}-L{c.line}" if c.start_line else f"L{c.line}"
    return f"#### [{c.severity}] `{c.path}` ({line_info})\n\n{c.body}"


def normalize_suggestion_block(body: str) -> str:
    """Đảm bảo có dòng trống (\\n\\n) trước ```suggestion và ``` đóng nằm trên dòng riêng."""
    body = re.sub(r"([^\n])\n?(```suggestion)", r"\1\n\n\2", body)
    body = re.sub(r"([^\n`])(```)(?=\s|$)", r"\1\n\2", body)
    return body


def post_review(
    repo: str,
    pr_number: str,
    commit_sha: str,
    headers: dict[str, str],
    review: ReviewResult,
    valid_hunks_by_file: dict[str, list[set[int]]],
) -> None:
    inline_comments: list[dict] = []
    fallback_comments: list[str] = []
    has_blocker = False

    for c in review.comments:
        if c.severity == "BLOCKER":
            has_blocker = True

        body_with_badge = f"**[{c.severity}]** {normalize_suggestion_block(c.body)}"
        if is_valid_inline_range(c.path, c.line, c.start_line, valid_hunks_by_file):
            payload_comment: dict = {
                "path": c.path,
                "line": c.line,
                "side": "RIGHT",
                "body": body_with_badge,
            }
            if c.start_line is not None and c.start_line < c.line:
                payload_comment["start_line"] = c.start_line
                payload_comment["start_side"] = "RIGHT"
            inline_comments.append(payload_comment)
        else:
            fallback_comments.append(format_fallback_comment(c))

    event = "REQUEST_CHANGES" if has_blocker else "COMMENT"

    summary_parts = [f"### 🤖 Gemini Code Review\n\n{review.summary}"]
    if fallback_comments:
        summary_parts.append(
            "\n---\n**Các nhận xét ngoài phạm vi diff hunk (không thể gắn inline):**\n\n"
            + "\n\n".join(fallback_comments)
        )
    summary_body = "\n".join(summary_parts)

    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews"
    payload = {
        "commit_id": commit_sha,
        "body": summary_body,
        "event": event,
        "comments": inline_comments,
    }

    resp = requests.post(url, headers=headers, json=payload, timeout=30)

    if resp.status_code == 422 and inline_comments:
        print(f"[WARN] GitHub API trả 422 khi đăng inline comment: {resp.text}. Chuyển sang fallback summary.")
        all_fallback = [format_fallback_comment(c) for c in review.comments]
        fallback_payload = {
            "commit_id": commit_sha,
            "body": (
                f"### 🤖 Gemini Code Review\n\n{review.summary}\n\n"
                "**Chi tiết nhận xét (đã gom tổng quan do giới hạn vị trí diff):**\n\n"
                + "\n\n".join(all_fallback)
            ),
            "event": event,
        }
        resp = requests.post(url, headers=headers, json=fallback_payload, timeout=30)

    resp.raise_for_status()
    print(f"[OK] Đã đăng review ({event}) với {len(inline_comments)} inline comment(s).")


def main() -> None:
    github_token = os.environ.get("GITHUB_TOKEN")
    gemini_api_key = os.environ.get("GEMINI_API_KEY")
    pr_number = os.environ.get("PR_NUMBER")
    repo = os.environ.get("REPO")

    missing = [
        name
        for name, val in [
            ("GITHUB_TOKEN", github_token),
            ("GEMINI_API_KEY", gemini_api_key),
            ("PR_NUMBER", pr_number),
            ("REPO", repo),
        ]
        if not val
    ]
    if missing:
        print(f"[ERROR] Thiếu biến môi trường: {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)

    headers = github_headers(github_token)
    pr_info = get_pr_info(repo, pr_number, headers)
    commit_sha = pr_info["head"]["sha"]
    files = get_pr_files(repo, pr_number, headers)

    diff_text, valid_hunks_by_file = build_diff_payload(files)
    if not diff_text.strip():
        print("[INFO] Không có diff text nào để review (có thể chỉ có file nhị phân).")
        return

    review = call_gemini_review(
        api_key=gemini_api_key,
        pr_title=pr_info.get("title", ""),
        pr_body=pr_info.get("body", ""),
        diff_text=diff_text,
    )
    post_review(repo, pr_number, commit_sha, headers, review, valid_hunks_by_file)


if __name__ == "__main__":
    main()
