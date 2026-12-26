# Gwen

Gwen là bot review Pull Request trên GitHub bằng Gemini API. Bot đọc diff, đối chiếu mô tả PR và báo cáo CI, sau đó đăng review với nhận xét inline và đề xuất sửa code ngay trên GitHub.

## Gọi Gwen

Comment lệnh review hoặc sinh testcase trên PR:

```text
@gwen review
@gwen rv
@gw review
@gw rv
@gwen testcase
@gwen tc
@gw testcase
@gw tc
@gwen test
@gw test
```

`@gwen` và `@gw` là hai alias gọi cùng một bot; `rv` và `review` bắt đầu review, `testcase`, `tc` và `test` sinh test đề xuất với cùng chức năng. Giữa alias và lệnh có ít nhất một dấu cách hoặc tab, trên cùng dòng. Không phân biệt chữ hoa/thường; có thể viết thêm lời nhắn, ví dụ `Nhờ @gwen tc PR này.` Nếu có nhiều lệnh trong một comment, chỉ lệnh hợp lệ đầu tiên được xử lý.

Bot chỉ xử lý comment **mới tạo** trên PR từ người dùng trong `ALLOWED_USERS`. Chỉnh sửa comment cũ không kích hoạt lại review. Comment từ tài khoản bot bị bỏ qua. Hai lệnh cũ đã được loại bỏ; biến `TRIGGER_KEYWORD` không còn được sử dụng.

Khi nhận xử lý comment có tag hợp lệ `@gw` hoặc `@gwen`, Gwen thả reaction 👀 vào chính comment đó để xác nhận đã thấy yêu cầu. Reaction áp dụng cho lệnh review, testcase và cả tag thiếu/sai lệnh được bot trả hướng dẫn. 👀 chỉ xác nhận đã nhận, không có nghĩa tác vụ đã hoàn tất. Nếu không thả được reaction, bot vẫn tiếp tục xử lý yêu cầu.

Sau khi đăng review thành công, Gwen tự thả reaction vào **phần review do bot vừa đăng**: 🎉 khi không có lỗi `BLOCKER` (`APPROVE`, kể cả chỉ có gợi ý), hoặc 😕 khi có lỗi `BLOCKER` (`REQUEST_CHANGES`). Hai reaction này không nằm trên comment tag và không áp dụng cho testcase. Nếu review lỗi, timeout hoặc chưa đăng được thì không có reaction kết quả; lỗi thả reaction không làm mất review đã đăng. 🎉 phản ánh kết luận của bot trong phạm vi review, không bảo đảm code không còn lỗi.

Nếu comment có mention hợp lệ `@gw` hoặc `@gwen` nhưng không có lệnh được hỗ trợ (ví dụ `@gw tcc`, `@gwen` hoặc đặt lệnh ở dòng kế tiếp), bot trả **“Không tìm thấy lệnh hợp lệ”** kèm danh sách lệnh review/testcase. Phản hồi này không gọi Gemini. Comment không gọi bot, mention sai như `@gwen-review`, người không có quyền và comment của bot vẫn được bỏ qua. Nếu comment có một lệnh hợp lệ, bot xử lý lệnh đó theo quy tắc phía trên.

Các alias là cú pháp ứng dụng nhận trong nội dung comment. Tên hiển thị và tài khoản đăng review vẫn do GitHub App quản lý; cấu hình trong repo không tự đổi tên App hoặc tạo hai tài khoản GitHub.

## Tính năng

### Sinh testcase tái hiện lỗi hành vi

Gọi `@gw tc` hoặc một alias tương ứng để Gwen phân tích diff Python, đọc source và test hiện có tại đúng head repository/SHA, rồi đề xuất tối đa 3 test dùng pytest hoặc unittest. Lệnh này đăng comment riêng, không tạo Pull Request Review, không approve/request changes và không commit hoặc sửa file trong PR.

Mỗi đề xuất gồm vị trí nghi lỗi, kỳ vọng, đoạn trích nguồn contract từ description/file đã đọc, nội dung test, đường dẫn lưu và lệnh chạy. Gwen kiểm tra schema, cú pháp Python, import khớp source đã đọc và vị trí finding trong diff. Thiếu contract, source hoặc fixture thì nêu giới hạn; không tự đặt yêu cầu để làm code thất bại.

**Test đề xuất — chưa chạy:** bot không thực thi code PR hoặc test mới trên server. Kiểm tra cấu trúc không xác nhận test gọi đúng hành vi, contract đúng hay test sẽ thất bại. Người review cần kiểm tra nội dung rồi chạy trong môi trường phù hợp. Test pass không chứng minh code đúng trong mọi trường hợp.

Loading, liên kết trả lời và thông báo lỗi của `testcase`/`tc`/`test` đều dùng nhãn **testcase**. Khi hoàn tất hoặc gặp lỗi, bot cập nhật chính comment loading thành kết quả cuối, không đăng thêm comment trạng thái testcase. Nếu ban đầu không tạo được loading hoặc comment đã bị xóa (GitHub trả 404), bot mới tạo comment kết quả thay thế. Trạng thái lỗi testcase không phải một review mới và không gửi approve/request changes.

Trước khi đăng kết quả, bot đọc lại head. Nếu PR đã đổi commit, comment ghi **stale**, giữ SHA cũ và hướng dẫn gọi lại. Đây là kiểm tra tại thời điểm công bố, không khóa PR khỏi cập nhật tiếp theo.

Gwen tiền xử lý bằng máy trước khi gọi model: chuẩn hóa CI, loại đúng dòng thêm mới đã có chẩn đoán tĩnh, rồi dùng AST chọn tối đa 3 hàm/method hoặc hằng số thay đổi. Model nhận các symbol nguyên vẹn, import/helper/nơi gọi trực tiếp và test/fixture liên quan; không nhận toàn bộ diff, file hay log CI thô. Một dòng có lỗi CI không khiến cả hàm bị bỏ qua. Nếu không còn candidate phù hợp, bot không gọi model và nêu rõ lý do.

Phần đọc source vẫn có giới hạn 20 file, 100 KB/file, tổng 60.000 ký tự và 25 giây. Bot đọc Python thay đổi, test được sửa trong PR hoặc có tên liên quan module, import cục bộ trực tiếp và tài liệu Markdown được nhắc bằng đường dẫn tương đối trong description; không mặc định đọc mọi test/config/README. Prompt dùng tối đa khoảng 24.000 ký tự cho các fragment source đã serialize; symbol vượt ngân sách được hoãn toàn bộ thay vì cắt giữa hàm. Description được chọn theo đoạn nguyên vẹn liên quan, tối đa 4.000 ký tự.

Mặc định các candidate được gộp trong một lượt sinh test. Nếu model trả `tests` rỗng và chỉ rõ `context_requests` trong danh mục symbol đã đọc, bot bổ sung context đúng symbol đó rồi thử thêm một lần. Không đọc URL hoặc file tùy ý theo yêu cầu model, không tự gọi model sửa test bị validation loại. Tổng tối đa 3 lượt gọi cho mỗi yêu cầu testcase, tính chung fallback và lượt bổ sung; mỗi lượt testcase tắt retry SDK và automatic continuation (với SDK hỗ trợ) để tránh tăng số request ngoài ngân sách. Phản hồi `CONTINUATION`/`MAX_TOKENS` được báo chưa hoàn tất, không công bố test dở dang. Luồng review thường giữ retry/fallback hiện có.

Testcase dùng biến riêng `GEMINI_TESTCASE_MODEL`, mặc định `gemini-3.5-flash-lite`, tiếp theo `gemini-3.1-flash-lite`, rồi các model còn lại trong allowlist. Model cấu hình luôn được thử trước. Mỗi lượt chờ tối đa 45 giây, giảm theo thời gian còn lại của job; vẫn tối đa 3 request, không thử hết danh sách bằng mọi giá. Lỗi timeout, HTTP 429/500/502/503/504 hoặc model không tồn tại cho phép chuyển model, chờ 1–2 giây giữa các lượt lỗi tạm thời; quota ngày và model không tồn tại chuyển ngay. Fallback 429 không đồng nghĩa quota ngày đã hết hay quota của project được tăng. Lỗi xác thực/quyền và lỗi schema không chuyển model.

Nếu mọi lượt đều thất bại, comment báo model/HTTP/lý do và trạng thái `unavailable`, không báo thiếu contract hoặc thành công với 0 test. Các kết quả `no_candidates`, `no_proposals`, `validation_rejected`, `configuration_error` được phân biệt trong log/outcome. Đổi thứ tự model không bảo đảm provider luôn khả dụng.

Có thể cấu hình thư mục chạy, source và test của testcase bằng các khóa `working_directory`, `source_root`, `test_root` trong mục `testcase` của `.gwen.json` tại gốc repo đích.

Các đường dẫn tính từ gốc repository; source/test root phải nằm trong working directory. Mặc định cả source root và working directory là gốc repo, test root là `tests`. Nếu chỉ đặt working directory, hai root mặc định theo thư mục đó. Bot đọc cấu hình đúng head SHA, giới hạn kích thước, chỉ nhận ba khóa đường dẫn, từ chối traversal/URL/lệnh hoặc cấu hình lỗi. Chỉ HTTP 404 mới dùng mặc định; lỗi quyền/mạng không bị coi là không có cấu hình. Import tuyệt đối cục bộ được đọc dưới source root; test liên quan được tìm trong test root. Comment ghi đường dẫn lưu từ gốc repo và thư mục chạy tương ứng. Người dùng chuẩn bị dependencies và đưa source root lên Python import path nếu dự án cần; bot không cài dependencies hoặc chạy code PR. Cấu hình này chỉ áp dụng phần Python, chưa bổ sung sinh test React/TypeScript.

Chưa hỗ trợ đầy đủ import động, cấu trúc package/fixture phức tạp, thay đổi chỉ xóa code hoặc ngôn ngữ khác. Khi thiếu context/contract, bot nêu giới hạn thay vì đoán. Test sinh ra tối đa 10.000 ký tự/test.

### Tiền xử lý bằng CI

Workflow [Python checks](.github/workflows/ci.yml) chạy trên PR và khi push `main`: Ruff kiểm tra lỗi cú pháp/tên chưa định nghĩa, mypy kiểm tra kiểu trong backend/module, rồi chạy toàn bộ unittest hiện có. Cấu hình nằm trong `ruff.toml` và `mypy.ini`; dependency phát triển nằm trong `requirements-dev.txt`. Chưa bật kiểm tra format toàn repo.

CI checkout đúng head SHA, dùng token chỉ đọc, không giữ credential trong checkout và không cấp secret ứng dụng cho test. Workflow vẫn upload artifact `gwen-ci-context` khi bước kiểm tra thất bại. `00-summary.json` chứa SHA/repository, trạng thái từng công cụ và finding có `tool`, `rule_id`, `path`, `line`, `message`, `head_sha`; log có giới hạn kích thước, artifact lưu 7 ngày. Lỗi cài dependencies trước khi chạy checks có thể khiến chưa có báo cáo.

Lệnh testcase chỉ dùng JSON summary hoàn chỉnh trong `gwen-ci-context` có SHA/repository trùng head. Kết quả được rút thành trạng thái công cụ và finding có vị trí; log thô không được gửi cho model. Chẩn đoán từ Ruff/mypy/Pyright chỉ loại đúng dòng đã báo khi check thất bại; báo cáo cũ, thiếu identity, sai cấu trúc hoặc bị cắt không được dùng để loại candidate. Với mỗi công cụ, ưu tiên summary mới nhất mà bot đọc được. Lỗi test không có mapping vị trí đáng tin cậy vẫn là context tham khảo, không tự loại cả hàm. Check pass, check fail và chưa kiểm tra là các trạng thái riêng; artifact vẫn là dữ liệu không đáng tin cậy, CI pass không xác nhận test mới đã chạy.

Với repo khác cài Gwen, cần workflow tương ứng xuất artifact text/JSON của chính repo đó; workflow trong repo này không tự được cài sang repo đích. Đợi CI hoàn tất rồi gọi `@gwen tc` để dùng báo cáo mới.

### Review và đề xuất sửa code

- Đọc diff và đăng **Pull Request Review** với tiêu đề **Gemini Code Review**.
- Tóm tắt kết quả, thêm nhận xét inline theo dòng/hunk và phân loại `BLOCKER` hoặc `SUGGESTION`.
- Dùng khối `suggestion` để GitHub hiển thị **Suggested change / Commit suggestions** khi có đề xuất phù hợp.
- Gửi `REQUEST_CHANGES` khi có `BLOCKER`.
- Khi không có `BLOCKER` (kể cả khi chỉ có `SUGGESTION`), gửi Pull Request Review với `event: APPROVE`, tương ứng lựa chọn **Approve** trong **Finish your review** của GitHub. Các gợi ý vẫn được giữ trong review; phần **Approve — Sẵn sàng để merge** nhắc điều kiện CI và bảo vệ nhánh.
- Ghi model thực tế đã dùng trong kết quả. Khi Gemini lỗi, bot báo trạng thái thay vì tạo review giả.

### Trạng thái duyệt PR

| Kết quả review | Trạng thái gửi lên GitHub |
| --- | --- |
| Không có nhận xét | **Approve** (`APPROVE`) |
| Chỉ có `SUGGESTION` | **Approve** (`APPROVE`), kèm các gợi ý sửa code |
| Có ít nhất một `BLOCKER` | **Request changes** (`REQUEST_CHANGES`) |

Bot gửi trạng thái qua API Pull Request Reviews cho đúng head commit đã review. Đây là lựa chọn **Approve** trong hộp **Finish your review**, không chỉ là chữ “Approve” trong nội dung comment. Nếu GitHub từ chối vị trí nhận xét inline, bot chuyển nhận xét vào phần tổng kết và giữ nguyên trạng thái duyệt.

Approve không tự merge PR hoặc bỏ qua CI và quy tắc bảo vệ nhánh. Review cần được gửi bằng tài khoản GitHub App của bot; tác giả PR không thể tự approve PR của mình.

### Đọc context của PR và báo cáo CI

Gwen đọc title/description để đối chiếu mục tiêu với thay đổi code. Bot còn đọc Actions artifacts dạng text của **đúng head commit và head repository**: báo cáo test, coverage, log, JSON, XML, SARIF, Markdown, CSV, YAML hoặc HTML dạng văn bản. Đợi workflow upload artifact hoàn tất trước khi gọi nếu muốn review dùng báo cáo mới.

Mỗi yêu cầu xét tối đa 5 workflow run hoàn tất, 10 artifact/run và tải tối đa 3 artifact, mỗi ZIP tối đa 2 MB. Mỗi ZIP đọc tối đa 30 mục, mỗi file text tối đa 100 KB; tổng context báo cáo khoảng 12.000 ký tự. Description tối đa 12.000 ký tự; diff có thể được rút ngắn theo ngân sách input.

Artifact được đọc trong bộ nhớ, không thực thi hoặc giải nén ra ổ đĩa. Bot bỏ qua file nhị phân, file quá lớn, đường dẫn không hợp lệ, ZIP mã hóa và artifact hết hạn. Thiếu quyền hoặc lỗi tải artifact không chặn review diff. Chưa hỗ trợ ảnh, PDF hay tải file từ URL trong description.

### Theo dõi tiến trình

Mỗi yêu cầu có một comment loading riêng với hoạt ảnh Gwen đang chạy, liên kết về comment gọi bot. Comment cập nhật khi đọc context, chờ model, chuyển model, hoàn tất hoặc gặp lỗi. Các yêu cầu đồng thời không ghi đè trạng thái của nhau.

Sau khi GitHub xác nhận đăng review thành công, Gwen xóa comment loading và comment trạng thái model do chính yêu cầu đó tạo. Bot không xóa comment người dùng, thread review hoặc comment của yêu cầu khác. Nếu lỗi hoặc hết thời gian, comment lý do được giữ lại và bỏ hoạt ảnh. Lỗi cập nhật/xóa comment không làm hỏng review.

Với lệnh testcase, comment loading được giữ lại và cập nhật thành kết quả/test đề xuất hoặc lý do lỗi; hoạt ảnh được bỏ ở trạng thái cuối. Lỗi Gemini hiển thị model, HTTP status và loại lỗi khi có. Nếu GitHub trả lỗi ghi không rõ đã thành công hay chưa (ví dụ timeout), bot không POST lại để tránh tạo comment trùng; cần kiểm tra comment và log trước khi gọi lại.

Hoạt ảnh nằm trong `assets/gwen-loading.png` (APNG trong suốt), được làm mượt từ GIF nguồn `assets/source/03-run-left.gif`. Giữ nguyên 8 khung hình, thời lượng từng khung và vòng lặp; ảnh được nội suy Lanczos lên 384 × 416 rồi làm mượt nhẹ với alpha nhân trước để tránh viền tối. Bot hiển thị ở 192 × 208; APNG giữ được viền bán trong suốt trên cả nền sáng và tối, không bị giới hạn alpha nhị phân của GIF.

Thẻ ảnh chỉ đặt `width="192"`, để trình duyệt tự tính chiều cao theo tỷ lệ gốc. Không thêm `height`: GitHub sẽ tự chèn nền `--bgColor-muted` khi có cả hai kích thước, tạo khung nền lệch màu comment. Giữ nền trong suốt giúp Gwen hòa với nền GitHub ở cả giao diện sáng và tối.

Trước khi làm mượt, script nối khe đứt một pixel bằng phép đóng hình thái 3 × 3, lấy màu lân cận để vá khe và loại chấm rời tối đa 6 pixel. GIF nguồn được giữ nguyên để có thể điều chỉnh lại mức sửa.

Tạo lại bằng `python scripts/generate_loading_animation.py` sau khi cài Pillow (`python -m pip install Pillow`); server không cần Pillow. Ảnh được tải từ nhánh `main` sau khi merge; text vẫn đọc được khi ảnh không hiển thị. Đây là minh họa, không phải heartbeat; nếu quá 5 phút chưa cập nhật, kiểm tra PR và log trước khi gọi lại.

### Chọn model và xử lý lỗi review

Lệnh review ưu tiên `GEMINI_MODEL` (mặc định `gemini-4-hydrogen`), rồi chuyển xuống các model kế tiếp khi gặp lỗi cho phép fallback:

```text
gemini-4-hydrogen → gemini-3.8-flash → gemini-3.6-flash
→ gemini-3.5-flash-lite → gemini-3.1-flash-lite
```

Thông báo timeout, quá tải và chuyển model được cập nhật ngay trong cùng một comment tiến trình, thay thế trạng thái trước đó; bot không đăng thêm comment riêng cho từng lần fallback. Nếu thất bại, comment này giữ lý do cuối cùng.

Với lệnh review, ngân sách mỗi model mặc định bắt đầu từ 180 giây và tăng thêm 60 giây cho mỗi khối 5.000 token ước lượng sau khối đầu tiên, tối đa 600 giây, bao gồm retry. Đây là mức trần trước khi phân bổ thời gian cho fallback. Token được ước lượng bằng số ký tự của system prompt và prompt thực gửi chia 3; đây không phải token count chính xác của model. Timeout cục bộ hoặc HTTP 504 chuyển sang model tiếp theo ngay, không gọi lại cùng model. Chỉ HTTP 503 được retry một lần sau 2 giây nếu lượt model đó còn đủ thời gian; 503 đến sát deadline chuyển model thay vì làm hết ngân sách toàn job. HTTP 429 chưa rõ loại hoặc giới hạn phút không được coi là hết quota ngày; lỗi xác thực/quyền truy cập không kích hoạt fallback. Nếu mọi model thất bại, bot báo lý do tương ứng.

Review giữ riêng 30 giây cuối để đăng kết quả/trạng thái và chỉ bắt đầu lượt model khi còn ít nhất 15 giây ngoài phần dự phòng này. Nếu còn model thấp hơn và đủ ít nhất 60 giây cho phần phân tích, lượt model thực sự đầu tiên được cấp tối đa một nửa thời gian còn lại sau khi trừ thêm 30 giây dự phòng chuyển model. Phần còn lại được giữ cho ít nhất một lượt fallback; các model bị cooldown bỏ qua không được tính là lượt đầu. Ví dụ còn nguyên ngân sách 270 giây: giữ 30 giây công bố, 30 giây chuyển model, cấp tối đa 105 giây cho model đầu. Thời gian chuẩn bị/lấy token và cập nhật tiến trình làm giảm ngân sách thực tế; ví dụ này không bảo đảm model sẽ trả lời kịp.

Fallback có thể dùng toàn bộ thời gian phân tích còn lại, vẫn chịu mức trần theo model. Lỗi trả về nhanh vẫn cho phép thử thêm model trong chuỗi; không cố chia thời gian cho toàn bộ danh sách. Khi không đủ thời gian cho hai lượt tối thiểu và phần chuyển model, bot dùng một lượt thay vì tạo hai timeout quá ngắn. Hết ngân sách của riêng một model được phân loại là timeout để xét fallback; hết ngân sách toàn review mới dừng job. Log ghi model, thứ tự lượt, ngân sách được cấp và thời gian tổng còn lại, không ghi prompt hoặc API key.

Cấu hình thời gian bằng biến môi trường trên môi trường chạy bot:

```env
REVIEW_MODEL_SECONDS=180
REVIEW_MODEL_TIMEOUTS={"gemini-4-hydrogen":300,"gemini-3.8-flash":240}
REVIEW_TOTAL_SECONDS=1260
```

`REVIEW_MODEL_SECONDS` là ngân sách cơ sở chung; `REVIEW_MODEL_TIMEOUTS` là JSON ghi đè ngân sách cơ sở theo tên model. Phần thời gian theo kích thước prompt được cộng sau khi chọn ngân sách cơ sở, tổng mỗi model không vượt 600 giây và luôn giảm theo deadline còn lại. Giá trị không hợp lệ, bằng 0 hoặc âm dùng mặc định; không hỗ trợ chờ vô hạn. JSON sai hoặc giá trị override không phải số nguyên dương được bỏ qua. Nếu tăng ngân sách model, cần bố trí ngân sách tổng đủ cho model chính, fallback và đăng kết quả. Trên Vercel, deadline ngắn hơn vẫn có thể khiến fallback không đủ thời gian; muốn chờ nhiều phút cho từng model cần chạy CLI/server có thời gian sống tương ứng. Hết thời gian, comment tiến trình báo review có thể chưa hoàn tất và hướng dẫn kiểm tra PR trước khi gọi lại `@gwen review`.


#### Khi Gemini trả phản hồi không dùng được

Bot kiểm tra trạng thái hoàn tất và cấu trúc phản hồi trước khi đăng review:

| Phản hồi Gemini | Phân loại | Xử lý |
| --- | --- | --- |
| JSON lỗi, ví dụ chuỗi chưa đóng (`Unterminated string`) | `invalid_response` | Chuyển sang model tiếp theo |
| JSON sai cấu trúc hoặc thiếu `summary`/`comments` | `invalid_response` | Chuyển sang model tiếp theo |
| Chưa hoàn tất (`MAX_TOKENS`, `CONTINUATION`), bị chặn hoặc rỗng | `incomplete_response` | Chuyển sang model tiếp theo |

Bot không gọi lại cùng model để sửa phản hồi, không nối hoặc tự vá JSON dở dang và không đăng review/approve từ các phản hồi trên. Với SDK hỗ trợ, automatic continuation được tắt để tránh tự gọi tiếp ngoài luồng fallback. Lỗi phản hồi không kích hoạt cooldown vì chưa đủ căn cứ kết luận model đang quá tải.

Các lần fallback dùng chung ngân sách review mặc định 1.260 giây trên CLI/server, dự kiến cho hai lượt model tối đa 600 giây và 60 giây cho xử lý khác; phần chuẩn bị lâu hơn sẽ giảm ngân sách mỗi lượt. Trên Vercel ngân sách vẫn bị chặn ở 270 giây để phù hợp giới hạn function 300 giây; chuyển model không đặt lại ngân sách. Nếu hết model hoặc hết thời gian, bot dừng và cập nhật lý do trong comment tiến trình hiện có. Không có kết quả review mới từ phản hồi bị loại. Quy tắc xử lý phản hồi của lệnh testcase giữ nguyên.

#### Đọc log lỗi review

Log phân biệt lỗi phản hồi với cost guard:

- `invalid_response`: JSON không hợp lệ hoặc không đúng cấu trúc review.
- `incomplete_response`: phản hồi chưa hoàn tất, bị chặn hoặc rỗng.
- `cost_guard`: model ngoài allowlist hoặc đầu vào vượt giới hạn token ước tính. Lỗi này dừng review; không chuyển model để vượt giới hạn.

Lỗi parse/validation không còn bị ghi nhầm thành “Cost guard chặn job”. Khi API trả được metadata, log ghi model, `finish_reason` và số token output/thinking để hỗ trợ chẩn đoán; không ghi nội dung phản hồi. Một lỗi `Unterminated string` chỉ xác nhận JSON không hoàn chỉnh, chưa đủ để kết luận đã hết thời gian hoặc chạm giới hạn output; cần đối chiếu `finish_reason` và log tương ứng.

Khi cấu hình Redis REST, lệnh review ưu tiên model mạnh nhất từ `GEMINI_MODEL` trở xuống chưa bị tạm bỏ qua: quá tải 503 nghỉ 5 phút, timeout nghỉ 2 phút, hết quota ngày nghỉ 1 giờ rồi kiểm tra lại bằng yêu cầu review thực tế (API hiện chưa cung cấp giờ reset qua parser). Không dùng cron/probe định kỳ và không tự chạy lại yêu cầu cũ. Khi hết thời gian nghỉ, một request được thử phục hồi model; các request đồng thời chuyển xuống model tiếp theo. Khóa thử phục hồi tự hết hạn sau thời gian còn lại của lượt review cộng 15 giây (tối thiểu 135 giây) nếu instance dừng. Nếu tất cả model đang nghỉ hoặc đang được thử phục hồi, bot báo để gọi lại sau.

Trạng thái được lưu chung giữa các instance, tách theo API key, namespace và `VERCEL_ENV`. Đây là trạng thái quan sát gần nhất, không bảo đảm model sẽ khả dụng ở lần gọi kế tiếp. Nếu Redis chưa được cấu hình hoặc gặp lỗi, review tiếp tục fallback thông thường từ model ưu tiên; không có bộ nhớ cooldown dùng chung trong trường hợp đó. Lệnh testcase không dùng trạng thái này. Danh sách model là allowlist của ứng dụng; khả năng truy cập, quota và chi phí phụ thuộc tài khoản Google.

## Cài đặt và triển khai

### 1. Cấu hình GitHub App

Cài App vào các repository cần review. Đăng ký sự kiện **Issue comment** và cấp quyền repository:

| Quyền | Mức truy cập | Mục đích |
| --- | --- | --- |
| Contents | Read-only | Đọc code và diff |
| Issues | Read and write | Nhận và quản lý comment tiến trình |
| Pull requests | Read and write | Đọc PR và đăng review/inline suggestions |
| Actions | Read-only | Đọc báo cáo CI từ artifacts |

Installation cần chấp nhận quyền mới nếu vừa bổ sung Actions. Trong phần General của GitHub App, đổi tên hiển thị thành **Gwen** nếu tên khả dụng. GitHub quyết định slug/login thực tế; alias `@gwen` và `@gw` vẫn được nhận từ nội dung comment.

### 2. Deploy lên Vercel

Import repo với **Root Directory** là gốc repo và framework **FastAPI**. Không đặt Dockerfile, Build Command hoặc Output Directory. `app.py` nạp ứng dụng dùng chung trong `github-app/app.py`; `vercel.json` đóng gói các module review.

Dependency runtime được khai báo trong `requirements.txt`. Giữ cấu hình công cụ CI trong `ruff.toml`/`mypy.ini`: nếu thêm `pyproject.toml`, cần khai báo đầy đủ dependency runtime ở đó vì Vercel có thể chọn file này thay cho `requirements.txt`. Thiếu PyJWT sẽ làm app dừng ngay khi import, trước khi tạo comment loading cho cả review và testcase.

Cấu hình các biến môi trường cho Production/Preview:

| Biến | Ý nghĩa / giá trị |
| --- | --- |
| `GEMINI_API_KEY` | API key từ Google AI Studio |
| `GEMINI_MODEL` | Model ưu tiên; mặc định `gemini-4-hydrogen` |
| `UPSTASH_REDIS_REST_URL` | Tùy chọn: HTTPS REST URL của Redis dùng chung cho trạng thái model review và điều phối job review/testcase |
| `UPSTASH_REDIS_REST_TOKEN` | Token có quyền đọc/ghi và EVAL của Redis REST; chỉ lưu trong biến môi trường server |
| `REVIEW_MODEL_STATE_NAMESPACE` | Tùy chọn: mặc định `gwen-review`; dùng cùng namespace cho các deployment cùng quota, khác namespace cho các project/quota khác nhau |
| `GWEN_JOB_NAMESPACE` | Mặc định `gwen-jobs`; cùng Redis và namespace chia sẻ giới hạn job, chống trùng và khóa PR/lệnh, kể cả khác API key hoặc môi trường deployment |
| `GWEN_JOB_MAX_CONCURRENCY` | Tổng job review + testcase đồng thời trong namespace; mặc định `2`, số nguyên từ `1` đến `100`; mọi instance dùng cùng giá trị |
| `GEMINI_TESTCASE_MODEL` | Model ưu tiên riêng cho `tc`/`test`/`testcase`; mặc định `gemini-3.5-flash-lite`, phải thuộc allowlist |
| `ALLOWED_USERS` | Danh sách GitHub login được gọi bot, cách nhau bằng dấu phẩy; mặc định `tranvanhuy13` |
| `GITHUB_APP_ID` | ID của GitHub App đang sử dụng |
| `GITHUB_WEBHOOK_SECRET` | Secret trùng cấu hình webhook GitHub App |
| `GITHUB_APP_PRIVATE_KEY` | Toàn bộ nội dung khóa `.pem` của GitHub App |

Nhập secrets trực tiếp trên Vercel; không commit khóa hoặc `.env`. Redeploy sau khi đổi biến môi trường. Kiểm tra `GET /health` trả:

```json
{"status":"ok","model":"gemini-4-hydrogen"}
```

Đặt Webhook URL của GitHub App thành `https://<production-domain>/webhook`, bật SSL verification. Domain phải cho phép GitHub truy cập, không yêu cầu đăng nhập Vercel. Webhook được kiểm tra chữ ký trước khi xử lý.

### 3. Thử review

Mở PR trong repo đã cài App, dùng tài khoản được phép và comment `@gwen review` hoặc một lệnh khác trong bảng trên. Gwen sẽ đăng tiến trình, rồi review và suggestions khi xử lý thành công.

Repo này chỉ chạy review qua GitHub App, không còn workflow review GitHub Actions. Nếu repo đích vẫn có workflow review cũ, tắt/xóa workflow đó để tránh hai bot cùng đăng kết quả.

## Giới hạn vận hành

Review dùng FastAPI `BackgroundTasks` trong cùng lần gọi function, chưa có hàng đợi bền vững hay cơ chế tự chạy lại toàn bộ job. HTTP 202 chỉ xác nhận đã nhận tác vụ.

### Nhiều nơi gọi bot cùng lúc

Khi có cả URL và token Redis REST, webhook dùng Lua/EVAL để kiểm tra và giữ suất xử lý nguyên tử trước khi lên lịch job. Các instance dùng cùng Redis và `GWEN_JOB_NAMESPACE` có chung các quy tắc:

- Tối đa `GWEN_JOB_MAX_CONCURRENCY` job review/testcase hoạt động, mặc định 2. PR khác nhau có thể chạy song song trong giới hạn này.
- Cùng PR và cùng lệnh chỉ có một job hoạt động. Alias review/rv dùng chung khóa review; testcase/tc/test dùng chung khóa testcase. Review và testcase trên một PR có thể chạy song song nếu còn suất.
- Comment gọi thêm khi cùng PR/lệnh đang bận nhận liên kết về comment yêu cầu đang chạy. Nếu đã hết suất toàn hệ thống, bot báo bận. Cả hai trường hợp **không xếp hàng**; cần đợi rồi gọi lại bằng comment mới.
- Khóa chống trùng dùng repository + comment ID, giữ 24 giờ cho cả yêu cầu được nhận và bị báo bận. Gửi lại cùng webhook trong khoảng này trả `duplicate`, không gọi model hoặc đăng lại thông báo. Comment mới vẫn chịu khóa PR và giới hạn chung.
- Job giải phóng suất trong `finally`, kể cả khi handler lỗi. Khóa có owner riêng; job cũ không thể xóa khóa của job mới. Lease được tính bằng ngân sách xử lý của loại job cộng 120 giây, được kiểm tra và làm mới ngay trước khi handler bắt đầu. Task chờ thread pool đến hết lease không được chạy model.

Ví dụ cấu hình, dùng cùng giá trị trên các deployment chia sẻ quota:

```env
GWEN_JOB_NAMESPACE=gwen-shared-quota
GWEN_JOB_MAX_CONCURRENCY=2
```

Admission không tự tách theo API key hoặc `VERCEL_ENV`: các key/môi trường dùng chung quota cần dùng chung namespace. Chỉ đặt namespace khác khi muốn tách nhóm xử lý độc lập. Giới hạn số job không thay thế giới hạn request/token theo phút của Gemini; nhiều job vẫn có thể gặp 429. Cooldown model review hiện có giữ nguyên phạm vi cấu hình riêng.

Nếu cả URL và token Redis đều chưa cấu hình, bot giữ cách chạy cũ (`unmanaged` trong log), **không có giới hạn hay chống trùng dùng chung**. Nếu đã khai báo ít nhất một biến Redis nhưng cấu hình thiếu một phần, giới hạn không hợp lệ hoặc Redis lỗi, webhook trả HTTP 503 với `Retry-After: 15`, không lên lịch job mới. Nếu không xác nhận lại được lease trước khi chạy, job dừng và cố đăng thông báo. Không tự chuyển sang bộ đếm trong RAM vì mỗi instance có bộ nhớ riêng.

Đây là điều phối tiếp nhận, chưa phải queue/worker bền vững: instance dừng sau khi giữ suất có thể làm mất job, lease tự hết hạn nhưng không tự chạy lại. Redis có thể đã lưu receipt dù lời gọi EVAL bị timeout; lần gửi lại cùng comment sẽ bị coi là trùng để tránh xử lý hai lần. Tương tự, thông báo bận có thể không được đăng nếu instance dừng hoặc GitHub lỗi. Kiểm tra PR/log rồi dùng comment mới khi cần; không tự retry thao tác ghi kết quả chưa rõ đã thành công hay chưa.

Lease không có heartbeat, không cưỡng chế dừng handler và không bảo đảm loại trừ nếu một process bị treo hoặc chạy vượt cả ngân sách cộng phần đệm. Cần worker có quản lý vòng đời, hàng đợi bền vững và cơ chế điều tiết request/token để triển khai bước tiếp theo. Log admission ghi repo/PR, loại job, comment ID và trạng thái; không ghi token Redis.

### Deadline và cooldown model

Lệnh review dùng ngân sách cấu hình qua `REVIEW_TOTAL_SECONDS` (mặc định 1.260 giây, tối đa 3.600 giây), tính từ lúc handler bắt đầu, bao gồm lấy token GitHub, đọc PR, artifact, trạng thái model và gọi/chuyển model. Lời gọi model kết thúc trước deadline này 30 giây để chừa thời gian đăng kết quả lên GitHub; đọc PR/artifact còn chừa tối thiểu 15 giây cho model. Artifact vẫn có trần riêng 20 giây, được giảm theo deadline chuẩn bị còn lại. Comment loading và cập nhật tiến trình review cũng giảm timeout theo deadline, không dùng phần 30 giây dự phòng công bố; cập nhật trạng thái cuối được dùng phần này. Testcase giữ ngân sách 210 giây và timeout riêng 45 giây/lượt; SDK vẫn chặn request khi còn dưới 5 giây, trong khi luồng review xét ít nhất 15 giây trước khi vào lượt mới. Với `VERCEL=1`, ngân sách review luôn bị chặn ở 270 giây vì function trong `vercel.json` có giới hạn 300 giây; cleanup comment có ngân sách riêng 12 giây. Đây là deadline hợp tác qua timeout I/O, không phải worker có cơ chế cưỡng chế dừng; instance dừng đột ngột có thể để lại comment trạng thái cũ. Không có job nền cập nhật sau khi instance dừng. Xem Logs trên Vercel để chẩn đoán.

Để bật cooldown giữa các request trên Vercel, tạo/kết nối Redis có REST API tương thích Upstash, thêm URL và token ở trên vào môi trường deployment rồi redeploy. Không đưa token vào repository. Kiểm tra hai lần gọi review liên tiếp khi model trả 503: lần sau phải bỏ qua model đó trong 5 phút. Không cần cấu hình Vercel Cron. Chỉ tạo PR này chưa cấp phát Redis hoặc cập nhật biến môi trường của deployment.

## Phát triển cục bộ

Yêu cầu Python 3.12. Cài dependencies và chạy bộ kiểm thử:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

Chạy đầy đủ kiểm tra như CI:

```sh
python -m pip install -r requirements-dev.txt
python scripts/run_ci_checks.py
```

Script chạy cả ba công cụ kể cả khi một check thất bại, trả exit code khác 0 nếu có check lỗi và ghi báo cáo vào `ci-reports/` (không commit). Có thể đặt `CI_HEAD_SHA`/`CI_HEAD_REPOSITORY`; nếu không đặt SHA thì dùng `git rev-parse HEAD`.

Mỗi yêu cầu testcase ghi metrics JSON trong log: số candidate/dòng CI đã loại, ký tự source đã đọc/đã chọn, kích thước CI trước/sau chuẩn hóa, số lượt gọi model, thời gian từng lượt và token input/output/thinking/total do API báo. Tổng token đã biết cộng mọi lượt, gồm cả bổ sung và fallback; lượt lỗi thiếu metadata khiến `usage_complete=false`, không được coi là miễn phí. `tokens_per_accepted_proposal` chỉ tính khi có đủ metadata và ít nhất một test qua validation; đây chưa phải chi phí/test chạy thành công. Comment kết quả có bản tóm tắt gọn, không thêm comment metrics riêng. Test fixture kiểm tra giảm context; chưa có kết luận mức tiết kiệm quota thực tế trên project.

Schema gửi qua `response_schema` được chuyển đổi riêng khỏi model Pydantic dùng để validate kết quả. Gemini Developer API đã trả HTTP 400 với `additional_properties` do `extra="forbid"` sinh ra, dù SDK vẫn serialize được. Adapter loại trường đó khỏi schema gửi đi ở cả object ngoài và object lồng nhau; ứng dụng vẫn dùng model gốc để chặn field thừa, đường dẫn sai và giới hạn kích thước. Regression tests chạy qua SDK thật với HTTP transport giả lập từ chối đúng field gây lỗi, rồi đi hết luồng source → kết quả model không rỗng → validation → một comment cuối. Chúng không gọi Gemini trực tiếp.

Để kiểm tra khả năng sinh test với Gemini thật, cung cấp `GEMINI_API_KEY` qua môi trường và chạy `python scripts/smoke_testcase.py` (tùy chọn `GEMINI_TESTCASE_MODEL`). Script gửi đúng một request với fixture lỗi chia nguyên nhỏ, dùng prompt/schema/validation thật, không thực thi test hoặc truy cập GitHub, không in key/payload. Kết quả JSON gồm trạng thái, số đề xuất qua validation và usage; exit 0 chỉ khi có đề xuất hợp lệ về cấu trúc, chưa chứng minh test thực thi đúng. Lượt này tiêu thụ quota API; script không được chạy tự động trong CI.

Cấu trúc chính:

```text
app.py                          Entrypoint Vercel
vercel.json                     Cấu hình đóng gói và thời gian function
github-app/app.py               Webhook, nhận lệnh Gwen, xác thực và gọi review
.github/scripts/job_admission.py   Chống trùng, khóa PR/lệnh và giới hạn job qua Redis REST
.github/scripts/review.py       Gemini, fallback, tạo review và suggestions
.github/scripts/review_context.py   Context PR và Actions artifacts
.github/scripts/review_progress.py  Comment tiến trình và cleanup
.github/scripts/testcase.py      Schema, sinh/validate test đề xuất và comment kết quả
.github/scripts/testcase_context.py  Đọc source/test đúng head SHA, không thực thi
.github/scripts/testcase_selection.py  Chuẩn hóa CI, chọn symbol/context bằng AST
.github/workflows/ci.yml         Ruff, mypy, unittest và upload báo cáo
scripts/run_ci_checks.py         Chạy checks và xuất JSON/log cho Gwen
assets/                         APNG loading và GIF nguồn
tests/                          Kiểm thử webhook và luồng review
```

### Kiểm tra yêu cầu và trường hợp biên khi review

Review dùng `temperature=0` để giảm biến động giữa các lần gọi. Prompt yêu cầu đối chiếu từng tiêu chí trong PR description với diff, kiểm tra dưới/bằng/trên ngưỡng, dữ liệu rỗng, giá trị 0 và độ chính xác số học khi phù hợp. Bot tiếp tục rà soát sau lỗi đầu tiên và báo riêng các lỗi độc lập có bằng chứng, không ép số lượng nhận xét. Luồng sinh testcase giữ `temperature=0.2`.

Đây vẫn là một lượt review; thay đổi không bảo đảm kết quả giống hệt hoặc phát hiện đủ lỗi. Đánh giá chất lượng bằng các PR có lỗi đã biết qua nhiều lần chạy, đối chiếu lỗi tìm đúng, bỏ sót và báo nhầm. Test tự động vẫn là bằng chứng xác nhận hành vi.
