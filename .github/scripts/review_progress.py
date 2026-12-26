"""One progress comment per review request; animation needs no polling."""

import logging
import time

import requests

logger = logging.getLogger(__name__)
REVIEW_RESULT_RESERVE_SECONDS = 30
ANIMATION_URL = (
    "https://raw.githubusercontent.com/tranvanhuy13/gwen-reviewer/"
    "main/assets/gwen-loading.png"
)


class ReviewProgress:
    def __init__(self, repo, pr_number, headers, model, request_comment_id=None, task="review", deadline=None):
        self.repo = repo
        self.pr_number = pr_number
        self.headers = headers
        self.model = model
        self.task = task
        self.request_comment_id = request_comment_id
        self.comment_id = None
        self.finalized = False
        self.terminal_attempted = False
        self.status_comment_ids = set()
        self.started = time.monotonic()
        self.deadline = deadline

    def _timeout(self, loading=False):
        if self.deadline is None:
            return 10
        cutoff = self.deadline - (REVIEW_RESULT_RESERVE_SECONDS if loading else 0)
        return max(0, min(10, cutoff - time.monotonic()))

    def _body(self, message, loading=False):
        body = "### 🤖 Gwen\n\n"
        if self.request_comment_id:
            body += (f"[Yêu cầu {self.task}](https://github.com/{self.repo}/pull/{self.pr_number}"
                     f"#issuecomment-{self.request_comment_id})\n\n")
        if loading:
            # GitHub adds a muted background when both dimensions are supplied.
            # Width alone preserves the APNG's transparency and natural ratio.
            body += (f'<img src="{ANIMATION_URL}" alt="Gwen đang chạy, chờ kết quả {self.task}" '
                     'width="192">\n\n')
            body += "**Đang tải… đang chờ Gemini phản hồi.**\n\n"
        body += message
        if loading:
            body += ("\n\n<sub>Trạng thái được cập nhật khi tác vụ chuyển bước. "
                     "Nếu quá 5 phút chưa có cập nhật, hãy kiểm tra trạng thái trước khi gọi lại.</sub>")
        return body

    def __enter__(self):
        timeout = self._timeout(loading=True)
        if timeout <= 0:
            return self
        try:
            response = requests.post(
                f"https://api.github.com/repos/{self.repo}/issues/{self.pr_number}/comments",
                headers=self.headers,
                json={"body": self._body(f"Đã nhận yêu cầu. Model ưu tiên: `{self.model}`.", loading=True)},
                timeout=timeout,
            )
            response.raise_for_status()
            comment_id = response.json().get("id")
            if (isinstance(comment_id, int) and not isinstance(comment_id, bool)
                    and comment_id > 0 and comment_id != self.request_comment_id):
                self.comment_id = comment_id
        except (requests.RequestException, ValueError):
            logger.warning("Không thể tạo comment tiến trình cho %s#%s", self.repo, self.pr_number)
        return self

    def _update(self, message, loading=False):
        if self.comment_id is None:
            return
        timeout = self._timeout(loading)
        if timeout <= 0:
            return
        try:
            response = requests.patch(
                f"https://api.github.com/repos/{self.repo}/issues/comments/{self.comment_id}",
                headers=self.headers, json={"body": self._body(message, loading)}, timeout=timeout,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning("Không thể cập nhật comment tiến trình cho %s#%s", self.repo, self.pr_number)

    def phase(self, message):
        self._update(message, loading=True)

    def publish(self, body, timeout=10):
        """Turn this request's loading comment into its sole terminal result.

        Create a replacement only when the initial comment was unavailable or
        GitHub explicitly confirms that it no longer exists. An ambiguous write
        error must not cause a second POST.
        """
        self.terminal_attempted = True
        if self.comment_id is not None:
            response = requests.patch(
                f"https://api.github.com/repos/{self.repo}/issues/comments/{self.comment_id}",
                headers=self.headers, json={"body": body}, timeout=timeout,
            )
            if response.status_code == 404:
                self.comment_id = None
            else:
                response.raise_for_status()
                self.finalized = True
                return
        response = requests.post(
            f"https://api.github.com/repos/{self.repo}/issues/{self.pr_number}/comments",
            headers=self.headers, json={"body": body}, timeout=timeout,
        )
        response.raise_for_status()
        self.finalized = True

    def track_status(self, comment_id):
        if (isinstance(comment_id, int) and not isinstance(comment_id, bool)
                and comment_id > 0 and comment_id != self.request_comment_id):
            self.status_comment_ids.add(comment_id)

    def _cleanup_after_review(self):
        # Only IDs returned when this job creates temporary comments are owned.
        # Never list/delete user comments, review threads, or another running job.
        deadline = time.monotonic() + 12
        pending = sorted(self.status_comment_ids)
        if self.comment_id is not None:
            pending.append(self.comment_id)
        for comment_id in dict.fromkeys(pending):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = requests.delete(
                    f"https://api.github.com/repos/{self.repo}/issues/comments/{comment_id}",
                    headers=self.headers, timeout=min(4, remaining),
                )
                if response.status_code != 404:
                    response.raise_for_status()
                self.status_comment_ids.discard(comment_id)
                if comment_id == self.comment_id:
                    self.comment_id = None
            except requests.RequestException:
                logger.warning("Không thể dọn comment trạng thái %s cho %s#%s",
                               comment_id, self.repo, self.pr_number)

    def finish(self, result):
        if self.finalized:
            return
        status = result.get("status")
        if status in ("reviewed", "testcase_generated"):
            self._cleanup_after_review()
            if self.comment_id is None:
                return
            message = (f"✅ **{self.task.capitalize()} hoàn tất** bằng `{result.get('model', self.model)}`. "
                       f"[Xem kết quả](https://github.com/{self.repo}/pull/{self.pr_number}).")
        elif status == "daily_quota_exhausted":
            message = f"⏸️ **Đã dừng:** tất cả model đã hết quota ngày. Chưa có kết quả {self.task} mới."
        elif status == "unavailable":
            message = result.get("message") or (
                f"⚠️ **Model `{result.get('model', self.model)}` chưa khả dụng.** Đã dừng chờ."
            )
        elif status == "skipped":
            message = f"ℹ️ **Không có diff phù hợp cho {self.task}.** Tác vụ đã kết thúc."
        elif status == "budget_exhausted":
            message = ("⏱️ **Đã dừng vì thời gian còn lại không đủ cho lượt phân tích tiếp theo.** "
                       "Bot giữ thời gian để công bố trạng thái và không tiếp tục chuyển model. "
                       "Review có thể chưa hoàn tất. Kiểm tra kết quả trên PR trước khi gọi lại bằng `@gwen review`.")
        else:
            message = "ℹ️ Tác vụ đã kết thúc. Kiểm tra kết quả và comment trạng thái trên PR."
        self._update(f"{message}\n\nThời gian xử lý: {time.monotonic() - self.started:.0f} giây.")

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None and not self.finalized:
            self._update(f"❌ **{self.task.capitalize()} gặp lỗi và đã dừng.** Kiểm tra comment trạng thái hoặc log trước khi thử lại.")
        return False
