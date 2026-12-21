# gemini-pr-reviewer

## Deploy GitHub App lên Vercel

Import repo vào Vercel với **Root Directory** là gốc repo và framework
**FastAPI**. Không đặt Dockerfile, Build Command hoặc Output Directory.
`app.py` nạp ứng dụng dùng chung và `vercel.json` đóng gói cả module review.

Thêm các biến sau cho **Production** và **Preview**:

| Biến | Giá trị |
| --- | --- |
| `GEMINI_API_KEY` | API key của bạn từ Google AI Studio |
| `GEMINI_MODEL` | `gemini-4-hydrogen` |
| `ALLOWED_USERS` | `tranvanhuy13` |
| `GITHUB_APP_ID` | `6321220` |
| `GITHUB_WEBHOOK_SECRET` | Chuỗi ngẫu nhiên, trùng Secret của GitHub App |
| `GITHUB_APP_PRIVATE_KEY` | Toàn bộ nội dung file `.pem` |

Nhập secret trực tiếp trong Vercel; không commit file khóa hoặc `.env`.
Redeploy sau khi thay đổi biến môi trường. Kiểm tra `/health` trả
`{"status":"ok","model":"gemini-4-hydrogen"}`.

Trong GitHub App, đặt Webhook URL thành `https://<production-domain>/webhook`,
giữ SSL verification bật và đăng ký sự kiện **Issue comment** cùng quyền
**Contents: Read**, **Issues: Read and write**, **Pull requests: Read and write**.
Cài App vào các repo cần dùng, rồi comment `@gemini-bot review` trên một PR.
Production domain phải truy cập được từ GitHub, không yêu cầu đăng nhập Vercel.

Review dùng FastAPI `BackgroundTasks` trong cùng lần gọi function, chưa có
hàng đợi bền vững hoặc tự chạy lại toàn bộ job. Lệnh gọi Gemini có timeout
60 giây mỗi lần và tối đa 3 lần thử cho lỗi HTTP 500/502/503/504, với thời gian
chờ tăng dần; HTTP 429 dừng ngay. Giới hạn function là 300 giây; tác vụ có thể
bị ngắt nếu vượt giới hạn hoặc instance dừng. Xem Logs trên Vercel để kiểm tra
kết quả; HTTP 202 chỉ xác nhận đã nhận tác vụ.

Bot review code tự động trên GitHub Pull Request bằng GitHub Actions và Gemini API (`gemini-2.5-flash`, Python 3.12).

## Cấu trúc dự án

```text
gemini-pr-reviewer/
├── .github/
│   ├── scripts/
│   │   └── review.py
│   └── workflows/
│       └── gemini-review.yml
├── .gitignore
├── README.md
└── requirements.txt
```

## Cài đặt nhanh trong 3 bước

1. **Giải nén & đưa vào repo GitHub**
   - Copy toàn bộ thư mục `.github/` và file `requirements.txt` vào thư mục gốc (root) của repo cần dùng, sau đó push lên nhánh mặc định (`main`).
   - *(Hoặc tạo trực tiếp một repo mới từ thư mục này nếu muốn thử nghiệm độc lập.)*

2. **Thêm Secret `GEMINI_API_KEY`**
   - Vào **Settings → Secrets and variables → Actions → New repository secret**.
   - Name: `GEMINI_API_KEY`
   - Secret: API key lấy từ Google AI Studio.
   - `GITHUB_TOKEN` được GitHub Actions tự cấp sẵn (đã khai báo quyền `pull-requests: write`, `contents: read`, `issues: write` trong workflow).

3. **Kích hoạt review**
   - Mở một Pull Request bất kỳ trên repo.
   - Để lại comment có chứa `@gemini-bot review`.
   - Bot sẽ tự động đọc diff, phân tích bằng Gemini, đăng inline comment kèm nút **Commit suggestion** và đặt trạng thái `REQUEST_CHANGES` nếu có lỗi `BLOCKER` (hoặc `COMMENT` nếu chỉ có `SUGGESTION`).

## Tùy biến nhanh

- Đổi model bằng cách đặt biến môi trường `GEMINI_MODEL` trong `.github/workflows/gemini-review.yml` (mặc định: `gemini-2.5-flash`).
- Nếu muốn bot tự động `APPROVE` khi không có `BLOCKER`, đổi `"COMMENT"` thành `"APPROVE"` tại hàm `post_review` trong `.github/scripts/review.py`.
