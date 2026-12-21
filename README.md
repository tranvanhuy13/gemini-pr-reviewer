# huy reviewer

Bot review PR bằng Gemini. Lệnh gọi: **`@huy-reviewer review`**.
Lệnh cũ `@gemini-bot review` vẫn được hỗ trợ.

Review tự động chỉ chạy qua GitHub App `gemini-pr-reviewer-huy[bot]` trên
Vercel. Repo không còn workflow review bằng GitHub Actions để tránh cùng
một lệnh tạo hai lượt review/comment dưới hai danh tính khác nhau.

Kết quả cuối vẫn là **Pull Request Review** như trước: tiêu đề **Gemini Code
Review**, tóm tắt, nhận xét inline theo dòng/hunk, nhãn BLOCKER/SUGGESTION và
khối `suggestion` để GitHub hiển thị **Suggested change / Commit suggestions**.
Có BLOCKER thì gửi `REQUEST_CHANGES`; chỉ có gợi ý thì gửi `COMMENT`.
Comment loading/tình trạng model không thay thế bản review cuối. Nếu Gemini
không trả được kết quả, bot chỉ báo trạng thái, không tự tạo review giả.

## Trạng thái loading trên PR

Ngay khi bắt đầu xử lý, bot tạo một comment có GIF robot đọc code và dòng
**“Đang tải… đang chờ Gemini phản hồi.”** Comment liên kết tới yêu cầu review
ban đầu và được cập nhật khi đọc context, chờ từng model, hoàn tất, hết quota
hoặc gặp lỗi. Mỗi yêu cầu sở hữu comment riêng; các tác vụ đồng thời không
ghi đè trạng thái của nhau. Không tạo comment mới cho từng khung hình.

GIF nằm trong `assets/huy-reviewer-loading.gif`, được hiển thị từ nhánh `main`
của repo bot sau merge. Text vẫn đọc được nếu ảnh bị chặn hoặc chưa tải xong.
Nguồn tạo GIF là `scripts/generate_loading_gif.py` (chạy bằng Python có Pillow;
không cần Pillow trên server). Đây là hiệu ứng minh họa, không phải heartbeat.

Sau khi GitHub xác nhận đăng review thành công, bot xóa comment loading và
các comment trạng thái model do **chính lượt review đó** tạo ra, chỉ để lại
review tóm tắt/inline và các suggestion. Không quét/xóa comment người dùng,
comment của lượt khác hoặc thread review. ID comment tạm được theo dõi từ
phản hồi tạo comment, không suy đoán từ nội dung/tiêu đề.

Nếu review lỗi, hết quota hoặc hết thời gian thì giữ comment thông báo lý do
và bỏ GIF. Cleanup có ngân sách riêng 12 giây; lỗi xóa không biến review thành
công thành thất bại. Nếu xóa loading không được, bot cố cập nhật nó thành
hoàn tất. Lỗi tạo/cập nhật comment không chặn review. Nếu function bị tắt đột
ngột hoặc GitHub API không cho cập nhật/xóa, comment có thể giữ trạng thái cũ;
cần kiểm tra nếu quá 5 phút.
Không có polling hay job nền riêng để cập nhật comment sau khi instance dừng.

## Context: description và PR artifacts

Bot luôn đọc title/description của PR để đối chiếu mục tiêu, yêu cầu và tiêu chí
nghiệm thu với diff. Khi có, bot bổ sung báo cáo text trong GitHub Actions
artifacts của **đúng head commit và head repository** của PR: kết quả test,
coverage, log, JSON/XML/SARIF, Markdown, CSV, YAML hoặc HTML dạng văn bản.
Nếu muốn bot thấy báo cáo mới, đợi workflow upload artifact xong rồi gọi review.

Giới hạn mỗi yêu cầu: xét tối đa 5 workflow run đã hoàn tất, 10 artifact/run,
tải tối đa 3 artifact (2 MB/file ZIP); đọc tối đa 30 mục/ZIP và 100 KB/file text,
gom tối đa khoảng 12.000 ký tự báo cáo. Artifact được đọc trong bộ nhớ, không
giải nén ra ổ đĩa hoặc thực thi. Bỏ qua đường dẫn không hợp lệ, file nhị phân,
file quá lớn, ZIP mã hóa và artifact hết hạn. Chỉ tải qua API GitHub cùng URL
HTTPS do API cấp; token GitHub không được gửi tới storage download.

Description được giới hạn 12.000 ký tự. Title, description, artifact và diff
được đóng gói thành dữ liệu JSON; hướng dẫn hệ thống yêu cầu bỏ qua mọi chỉ
dẫn nhúng trong dữ liệu. Ngân sách input tính cả system prompt và context;
diff có thể được rút ngắn khi cần. Review cho biết số artifact đã đọc và hạn
chế context. Thiếu quyền, không có artifact hoặc lỗi tải không chặn review diff.

GitHub App cần thêm quyền repository **Actions: Read-only**, và installation
cần chấp nhận quyền mới. Quyền này dùng để đọc artifact của các workflow CI
trong repo được review, không dùng để chạy một bot review Actions thứ hai.
Chức năng này đọc Actions artifacts dạng text, chưa phân tích ảnh, PDF hay
file đính kèm từ URL trong description; không tự truy cập URL ngoài GitHub.

## Ưu tiên model và phản hồi tình trạng

Mỗi yêu cầu bắt đầu lại từ model cấu hình trong `GEMINI_MODEL` (đặt là
`gemini-4-hydrogen`). Bot lần lượt chuyển xuống khi API xác nhận hết quota
**ngày** qua `QuotaFailure` hoặc khi model tiếp tục trả 503/504 sau retry ngắn:

`gemini-4-hydrogen → gemini-3.8-flash → gemini-3.6-flash → gemini-3.5-flash-lite → gemini-3.1-flash-lite`.

Bot không ghi nhớ model fallback giữa các yêu cầu. Khi quota của model mạnh
nhất hồi lại, yêu cầu review kế tiếp dùng lại model đó ngay. Không có polling
để kiểm tra quota khi không có yêu cầu review, cũng không tự chạy lại job cũ.

Mỗi model có tối đa 2 lần thử (1 request ban đầu + 1 retry), timeout tối đa
15 giây/lần, thời gian chờ retry 1–2 giây. Sau lỗi 503/504 hoặc read timeout,
bot cập nhật comment loading và đăng lý do chuyển sang model kế tiếp.
Lỗi 429 chưa rõ loại hoặc giới hạn phút không được coi là hết quota ngày;
lỗi xác thực/quyền truy cập hoặc lỗi khác không kích hoạt fallback.
Nếu mọi model đều lỗi, bot dừng và báo đúng tình trạng; không gọi nhầm là
“hết quota ngày” khi có model đang quá tải.

Các bước đọc PR, lấy artifact, gọi model và chuyển model dùng chung ngân sách
xử lý 210 giây, tính từ lúc bắt đầu yêu cầu. Timeout của HTTP/Gemini giảm theo
thời gian còn lại; không khởi tạo lần gọi model khi còn dưới 5 giây.
Khi hết ngân sách, bot dừng fallback và đổi comment loading sang hết thời gian.
Phần thời gian còn lại trước giới hạn Vercel 300 giây dành cho báo trạng thái
và chi phí xác thực/khởi động. Đây là deadline kiểm tra giữa các bước và timeout
I/O, không phải cơ chế hủy cứng request đang truyền dữ liệu.
Review thành công ghi model thực sự đã dùng. Danh sách model là allowlist
của ứng dụng; quota và chi phí thực tế phụ thuộc cấu hình tài khoản Google.

## Áp dụng sau khi merge PR

1. Trên Vercel, đặt `GEMINI_MODEL=gemini-4-hydrogen` cho Production/Preview
   và redeploy commit đã merge. Việc fallback không thay đổi biến này.
2. Trong GitHub App **General**, đổi **GitHub App name** thành `huy reviewer`
   rồi Save. Xác nhận slug/login GitHub cấp là `huy-reviewer` /
   `huy-reviewer[bot]`; tên có thể đã được người khác dùng.
   Chỉ đổi tiêu đề trong mã không thay đổi danh tính bot do GitHub quản lý.
   Không cần tạo lại App, private key hoặc installation khi chỉ đổi tên.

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
Cài App vào các repo cần dùng, rồi comment `@huy-reviewer review` trên một PR.
Production domain phải truy cập được từ GitHub, không yêu cầu đăng nhập Vercel.

Review dùng FastAPI `BackgroundTasks` trong cùng lần gọi function, chưa có
hàng đợi bền vững hoặc tự chạy lại toàn bộ job. Lệnh gọi Gemini có timeout
tối đa 15 giây/lần và tối đa 2 lần thử; fallback khi hết quota ngày hoặc lỗi
503/504/timeout như trên. HTTP 429 không retry cùng model. Giới hạn function là 300 giây; tác vụ có thể
bị ngắt nếu vượt giới hạn hoặc instance dừng. Xem Logs trên Vercel để kiểm tra
kết quả; HTTP 202 chỉ xác nhận đã nhận tác vụ.

Bot review code tự động trên GitHub Pull Request bằng GitHub App và Gemini API (ưu tiên `gemini-4-hydrogen`, Python 3.12).

## Cấu trúc dự án

```text
gemini-pr-reviewer/
├── .github/
│   └── scripts/
│       ├── review.py
│       ├── review_context.py
│       └── review_progress.py
├── github-app/
│   ├── app.py
│   └── Dockerfile
├── .gitignore
├── README.md
└── requirements.txt
```

## Cài đặt nhanh trong 3 bước

1. **Deploy GitHub App**
   - Deploy repo bot lên Vercel theo hướng dẫn ở trên và cấu hình Webhook URL.
   - Không cần copy workflow review vào các repo muốn được review.

2. **Cấu hình và cài App**
   - Nhập `GEMINI_API_KEY` cùng các biến còn lại trực tiếp trong Vercel.
   - Cài `gemini-pr-reviewer-huy` vào repo cần review. App tự tạo installation token.
   - Nếu repo đó từng có workflow review dùng `GITHUB_TOKEN`, hãy tắt/xóa workflow
     đó để không phát sinh comment từ `github-actions[bot]`.

3. **Kích hoạt review**
   - Mở một Pull Request bất kỳ trên repo.
   - Để lại comment có chứa `@huy-reviewer review`.
   - Bot sẽ tự động đọc diff, phân tích bằng Gemini, đăng inline comment kèm nút **Commit suggestion** và đặt trạng thái `REQUEST_CHANGES` nếu có lỗi `BLOCKER` (hoặc `COMMENT` nếu chỉ có `SUGGESTION`).

## Tùy biến nhanh

- Đổi model ưu tiên bằng biến `GEMINI_MODEL` (mặc định: `gemini-4-hydrogen`).
- Nếu muốn bot tự động `APPROVE` khi không có `BLOCKER`, đổi `"COMMENT"` thành `"APPROVE"` tại hàm `post_review` trong `.github/scripts/review.py`.
