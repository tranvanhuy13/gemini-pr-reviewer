"""One progress comment per review request; animation needs no polling."""

import logging
import time

import requests

logger = logging.getLogger(__name__)
ANIMATION_URL = (
    "https://raw.githubusercontent.com/tranvanhuy13/gemini-pr-reviewer/"
    "main/assets/huy-reviewer-loading.gif"
)


class ReviewProgress:
    def __init__(self, repo, pr_number, headers, model, request_comment_id=None):
        self.repo = repo
        self.pr_number = pr_number
        self.headers = headers
        self.model = model
        self.request_comment_id = request_comment_id
        self.comment_id = None
        self.started = time.monotonic()

    def _body(self, message, loading=False):
        body = "### 🤖 huy reviewer\n\n"
        if self.request_comment_id:
            body += (f"[Yêu cầu review](https://github.com/{self.repo}/pull/{self.pr_number}"
                     f"#issuecomment-{self.request_comment_id})\n\n")
        if loading:
            body += f"![Robot đang đọc code, các hạt sáng quay quanh]({ANIMATION_URL})\n\n"
            body += "**Đang tải… đang chờ Gemini phản hồi.**\n\n"
        body += message
        if loading:
            body += ("\n\n<sub>Trạng thái được cập nhật khi tác vụ chuyển bước. "
                     "Nếu quá 5 phút chưa có cập nhật, hãy kiểm tra trạng thái trước khi gọi lại.</sub>")
        return body

    def __enter__(self):
        try:
            response = requests.post(
                f"https://api.github.com/repos/{self.repo}/issues/{self.pr_number}/comments",
                headers=self.headers,
                json={"body": self._body(f"Đã nhận yêu cầu. Model ưu tiên: `{self.model}`.", loading=True)},
                timeout=10,
            )
            response.raise_for_status()
            comment_id = response.json().get("id")
            if isinstance(comment_id, int) and not isinstance(comment_id, bool):
                self.comment_id = comment_id
        except (requests.RequestException, ValueError):
            logger.warning("Không thể tạo comment tiến trình cho %s#%s", self.repo, self.pr_number)
        return self

    def _update(self, message, loading=False):
        if self.comment_id is None:
            return
        try:
            response = requests.patch(
                f"https://api.github.com/repos/{self.repo}/issues/comments/{self.comment_id}",
                headers=self.headers, json={"body": self._body(message, loading)}, timeout=10,
            )
            response.raise_for_status()
        except requests.RequestException:
            logger.warning("Không thể cập nhật comment tiến trình cho %s#%s", self.repo, self.pr_number)

    def phase(self, message):
        self._update(message, loading=True)

    def finish(self, result):
        status = result.get("status")
        if status == "reviewed":
            message = (f"✅ **Review hoàn tất** bằng `{result.get('model', self.model)}`. "
                       f"[Xem kết quả](https://github.com/{self.repo}/pull/{self.pr_number}).")
        elif status == "daily_quota_exhausted":
            message = "⏸️ **Đã dừng:** tất cả model đã hết quota ngày. Chưa có review mới."
        elif status == "unavailable":
            message = (f"⚠️ **Model `{result.get('model', self.model)}` chưa khả dụng.** "
                       "Đã dừng chờ; xem comment tình trạng model để biết chi tiết.")
        elif status == "skipped":
            message = "ℹ️ **Không có diff phù hợp để review.** Tác vụ đã kết thúc."
        elif status == "budget_exhausted":
            message = ("⏱️ **Đã dừng vì hết thời gian xử lý cho phép.** "
                       "Không tiếp tục chuyển model. Kiểm tra kết quả trên PR trước khi gọi lại.")
        else:
            message = "ℹ️ Tác vụ đã kết thúc. Kiểm tra kết quả và comment trạng thái trên PR."
        self._update(f"{message}\n\nThời gian xử lý: {time.monotonic() - self.started:.0f} giây.")

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            self._update("❌ **Review gặp lỗi và đã dừng.** Kiểm tra comment trạng thái hoặc log trước khi thử lại.")
        return False
