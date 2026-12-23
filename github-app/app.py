import hashlib
import hmac
import logging
import os
import re
import time

import jwt
import requests
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request

from review import CostGuardError, DEFAULT_GEMINI_MODEL, github_headers, post_status_comment, run_pr_review
from testcase import DEFAULT_TESTCASE_MODEL, run_pr_testcase

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("gemini-pr-reviewer-app")

app = FastAPI(title="Gwen", version="1.1.0")

REVIEW_COMMAND = re.compile(
    r"(?<![\w@-])@(?:gwen|gw)[ \t]+(?:review|rv)(?![\w-])", re.IGNORECASE,
)
TESTCASE_COMMAND = re.compile(
    r"(?<![\w@-])@(?:gwen|gw)[ \t]+(?:testcase|test|tc)(?![\w-])", re.IGNORECASE,
)
BOT_MENTION = re.compile(r"(?<![\w@-])@(?:gwen|gw)(?![\w-])", re.IGNORECASE)
INVALID_COMMAND_HELP = (
    "Không tìm thấy lệnh hợp lệ. Hãy dùng một trong các lệnh sau trên cùng dòng:\n\n"
    "- Review code: `@gw review` hoặc `@gw rv`.\n"
    "- Sinh testcase: `@gw testcase`, `@gw tc` hoặc `@gw test`.\n\n"
    "Có thể thay `@gw` bằng `@gwen`; không phân biệt chữ hoa/thường."
)
GEMINI_MODEL = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip()
GEMINI_TESTCASE_MODEL = os.getenv("GEMINI_TESTCASE_MODEL", DEFAULT_TESTCASE_MODEL).strip()
ALLOWED_USERS = {
    u.strip().lower()
    for u in os.getenv("ALLOWED_USERS", "tranvanhuy13").split(",")
    if u.strip()
}


def _get_private_key() -> str:
    raw = os.environ.get("GITHUB_APP_PRIVATE_KEY", "")
    if not raw:
        raise RuntimeError("Thiếu biến môi trường GITHUB_APP_PRIVATE_KEY")
    return raw.replace("\\n", "\n")


def _verify_webhook_signature(payload: bytes, signature_header: str | None) -> None:
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(status_code=500, detail="Thiếu GITHUB_WEBHOOK_SECRET trên server")
    if not signature_header or not signature_header.startswith("sha256="):
        raise HTTPException(status_code=401, detail="Thiếu chữ ký X-Hub-Signature-256")

    expected = "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header):
        raise HTTPException(status_code=401, detail="Chữ ký webhook không hợp lệ")


def _create_app_jwt() -> str:
    app_id = os.environ.get("GITHUB_APP_ID", "")
    if not app_id:
        raise RuntimeError("Thiếu biến môi trường GITHUB_APP_ID")

    now = int(time.time())
    payload = {
        "iat": now - 60,
        "exp": now + 540,
        "iss": app_id,
    }
    return jwt.encode(payload, _get_private_key(), algorithm="RS256")


def _get_installation_token(installation_id: int) -> str:
    app_jwt = _create_app_jwt()
    url = f"https://api.github.com/app/installations/{installation_id}/access_tokens"
    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["token"]


def _react_to_mention(repo: str, comment_id: int | None, token: str) -> None:
    """Acknowledge accepted mentions without blocking the requested job on failure."""
    if type(comment_id) is not int or comment_id <= 0:
        return
    try:
        response = requests.post(
            f"https://api.github.com/repos/{repo}/issues/comments/{comment_id}/reactions",
            headers=github_headers(token), json={"content": "eyes"}, timeout=5,
        )
        response.raise_for_status()
    except requests.RequestException:
        logger.warning("Không thể thả reaction cho %s comment=%s", repo, comment_id)


def _handle_review_job(
    repo: str, pr_number: int, installation_id: int, request_comment_id: int | None = None,
) -> None:
    started = time.monotonic()
    token = None
    logger.info("Bắt đầu review %s#%s model=%s", repo, pr_number, GEMINI_MODEL)
    try:
        gemini_api_key = os.environ.get("GEMINI_API_KEY", "")
        token = _get_installation_token(installation_id)
        _react_to_mention(repo, request_comment_id, token)
        if not gemini_api_key:
            logger.error("Thiếu GEMINI_API_KEY trên server")
            return

        result = run_pr_review(
            repo=repo,
            pr_number=pr_number,
            github_token=token,
            gemini_api_key=gemini_api_key,
            model=GEMINI_MODEL,
            request_comment_id=request_comment_id,
        )
        logger.info(
            "Kết quả review %s#%s sau %.1fs -> %s",
            repo, pr_number, time.monotonic() - started, result,
        )
    except CostGuardError as guard_err:
        logger.warning("Cost guard chặn job %s#%s: %s", repo, pr_number, guard_err)
    except Exception:
        logger.exception("Lỗi khi xử lý review %s#%s", repo, pr_number)
        if token:
            try:
                post_status_comment(
                    repo, pr_number, github_headers(token),
                    "Không thể hoàn tất yêu cầu review do lỗi kết nối hoặc xử lý. "
                    "Chưa xác nhận có review mới; vui lòng kiểm tra PR trước khi thử lại.",
                    request_comment_id,
                )
            except Exception:
                logger.exception("Không thể đăng trạng thái cho %s#%s", repo, pr_number)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "model": GEMINI_MODEL}


def _handle_testcase_job(repo, pr_number, installation_id, request_comment_id=None):
    token = None
    try:
        api_key = os.environ.get("GEMINI_API_KEY", "")
        token = _get_installation_token(installation_id)
        _react_to_mention(repo, request_comment_id, token)
        if not api_key:
            raise ValueError("Thiếu GEMINI_API_KEY")
        run_pr_testcase(repo, pr_number, token, api_key, GEMINI_TESTCASE_MODEL, request_comment_id)
    except Exception:
        logger.exception("Lỗi testcase %s#%s", repo, pr_number)
        if token:
            try:
                post_status_comment(
                    repo, pr_number, github_headers(token),
                    "Không thể hoàn tất testcase. Chưa xác nhận có kết quả mới; "
                    "hãy kiểm tra PR trước khi gọi lại bằng `@gwen tc`.", request_comment_id,
                    task="testcase",
                )
            except Exception:
                logger.exception("Không thể đăng trạng thái testcase")


def _handle_invalid_command_job(repo, pr_number, installation_id, request_comment_id=None):
    """Reply only to an authorized user's explicit bot mention; no Gemini call."""
    try:
        token = _get_installation_token(installation_id)
        _react_to_mention(repo, request_comment_id, token)
        post_status_comment(repo, pr_number, github_headers(token), INVALID_COMMAND_HELP,
                            request_comment_id, task="command")
    except Exception:
        logger.exception("Không thể đăng hướng dẫn lệnh cho %s#%s", repo, pr_number)


@app.post("/webhook", status_code=202)
async def webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_github_event: str | None = Header(default=None),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict[str, str]:
    raw_body = await request.body()
    _verify_webhook_signature(raw_body, x_hub_signature_256)

    if x_github_event == "ping":
        return {"status": "pong"}

    if x_github_event != "issue_comment":
        return {"status": "ignored", "reason": f"event={x_github_event}"}

    data = await request.json()
    if data.get("action") != "created":
        return {"status": "ignored", "reason": "not_created"}

    issue = data.get("issue") or {}
    if "pull_request" not in issue:
        return {"status": "ignored", "reason": "not_pull_request"}

    sender = data.get("sender") or {}
    sender_login = (sender.get("login") or "").lower()
    if sender.get("type") == "Bot" or sender_login not in ALLOWED_USERS:
        return {"status": "ignored", "reason": f"unauthorized_sender={sender_login}"}

    comment_body = (data.get("comment") or {}).get("body") or ""
    review_match = REVIEW_COMMAND.search(comment_body)
    testcase_match = TESTCASE_COMMAND.search(comment_body)
    if not review_match and not testcase_match and not BOT_MENTION.search(comment_body):
        return {"status": "ignored", "reason": "no_trigger"}

    repo = (data.get("repository") or {}).get("full_name")
    pr_number = issue.get("number")
    installation_id = (data.get("installation") or {}).get("id")

    if not repo or not pr_number or not installation_id:
        raise HTTPException(status_code=400, detail="Thiếu thông tin repo, PR hoặc installation.id")

    comment_id = (data.get("comment") or {}).get("id")
    comment_id = comment_id if isinstance(comment_id, int) else None
    if not review_match and not testcase_match:
        background_tasks.add_task(
            _handle_invalid_command_job, repo, int(pr_number), int(installation_id), comment_id,
        )
        return {"status": "queued", "reason": "invalid_command", "repo": repo, "pr_number": str(pr_number)}
    background_tasks.add_task(
        # One job per comment: the first recognized command selects the mode.
        (_handle_testcase_job if testcase_match and (
            not review_match or testcase_match.start() < review_match.start()
        ) else _handle_review_job), repo, int(pr_number), int(installation_id), comment_id,
    )
    return {"status": "queued", "repo": repo, "pr_number": str(pr_number)}
