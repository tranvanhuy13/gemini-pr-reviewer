# gemini-pr-reviewer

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
