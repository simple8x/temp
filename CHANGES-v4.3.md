# OpenDuet Dots v4.3 (3.5.3): các finding còn mở sau review v4.2

Phạm vi theo yêu cầu: R2b (làm sạch lỗi ở mọi nơi), R25 (giới hạn tài nguyên của search), điều tra 2 test SKIP, thêm CI Node 18–22. Không viết lại kiến trúc, không thêm tính năng ngoài phạm vi, chưa push hay deploy. Bằng chứng cũ (`v4.1-evidence/`, `v4.2-evidence/`) giữ nguyên, không sửa.

## 1. R2b: rà đường đi của lỗi thô
| Đường đi | Ai thấy | Trước v4.3 | v4.3 |
|---|---|---|---|
| Lý do nhánh research lỗi → prompt tổng hợp | provider LLM | `safeReason` (v4.2) | Giữ nguyên, chuyển sang `redact.js` dùng chung |
| Log test thất bại → prompt Fixer | provider LLM | thô (4 000 ký tự cuối) | `scrubSecrets`: bỏ key/token/mật khẩu bị in ra; **giữ** đường dẫn, số dòng, tên test (Fixer cần chúng) |
| Lỗi bất ngờ của bước → `step.output` | UI; Fixer nếu là bước test | thô | `scrubSecrets`; bản gốc ghi `console.error` |
| `failRun` → `run.summary` + thông báo Android (màn hình khoá) | UI, thông báo | thô (gồm `res.error`, stderr của git) | `scrubSecrets` |
| Lỗi lịch nền, trình duyệt, xử lý tin nhắn → tin nhắn chat | UI, thông báo | thô | `scrubSecrets` qua `errText()`; bản gốc ghi `console.error` |
| Lỗi Merge / Tạo PR, lỗi 500 → phản hồi HTTP | UI | thô | `scrubSecrets` |
| Log của agent API | UI | key của chính kết nối đã được `redact` (từ v3) | Không đổi |
| Output thô của agent CLI và lệnh test trong log bước | UI (chủ hệ thống) | thô | **Không đổi, có chủ đích**: đây là output công cụ của chính bạn, cần nguyên văn để debug. Chỉ phần gửi cho provider (prompt Fixer) được làm sạch. |
| Câu trả lời của agent | UI | — | Không làm sạch, để không sửa nội dung model trả lời |

Hai mức trong `redact.js`:
- **`scrubSecrets`** (UI, thông báo, prompt Fixer): bỏ mật khẩu trong URL (`https://user:pass@`), tham số `token/key/sig/password…` trong query, `Bearer …`, `password=`, `secret:`, `token:`, `authorization:`, `x-api-key:`, và key có tiền tố quen thuộc (`sk-`, `ghp_`/`github_pat_`, `xox?-`, `AKIA…`, `AIza…`, JWT). Giữ đường dẫn, host, commit SHA 40 ký tự, số dòng và thông báo thường.
- **`safeReason`** (lý do lỗi gửi provider mà agent không cần chi tiết): thêm bỏ URL, đường dẫn tuyệt đối, mọi chuỗi liền ≥ 24 ký tự, cắt ở 200 ký tự.

Giới hạn còn lại: lọc theo mẫu. Bí mật không có nhãn và không có tiền tố quen thuộc (vd một mật khẩu ngắn in trần trong log test) vẫn có thể lọt.

## 2. R25: search
- **Đọc theo luồng:** đọc từng khối 64 KB qua `fs.readSync`, xử lý từng dòng mà không giữ cả dòng. RAM không phụ thuộc kích thước file hay độ dài dòng. Test: file một dòng 40 MB, không gọi `readFileSync`, RSS tăng < 20 MB.
- **Kết quả giống hệt cách cũ:** vẫn tách theo `\n`, `line.includes(text)`, hiển thị `line.trim().slice(0, 200)`, file có byte 0 bị bỏ qua cả file. Có test so từng dòng với cài đặt cũ (hơn 5 000 kết quả), gồm khớp vắt qua ranh giới khối, ký tự UTF-8 nhiều byte bị cắt giữa khối, CRLF, dòng dài 220 KB toàn khoảng trắng đầu dòng, dòng cuối không xuống dòng, file nhị phân có byte 0 sau 128 KB.
- **File không đọc được / biến mất giữa chừng:** trước đây ném lỗi làm hỏng **cả** lần search. Giờ bỏ qua file đó và ghi chú `[Không đọc được N file: …]`.
- **Giới hạn kích thước file:** thêm `OPENDUET_SEARCH_MAX_FILE_BYTES`, **mặc định tắt** (hành vi cũ). Bật thì bỏ qua file lớn hơn và báo tên (tối đa 10 tên) để agent dùng `read_file`. Giá trị sai thì không khởi động. Mình không tự chọn con số mặc định.
- **Chưa đổi:** search vẫn đồng bộ (chặn event loop trong lúc tìm) và vẫn đọc mọi file văn bản có thể tìm (tổng I/O theo kích thước repo). Đổi sang bất đồng bộ phải sửa vòng lặp gọi công cụ, ngoài phạm vi "sửa tối thiểu".

## 3. Hai test SKIP
| Test | Điều kiện chạy | Môi trường này | Cần gì để chạy thật |
|---|---|---|---|
| Trình duyệt Dot | Module `playwright` tải được từ thư mục app **và** `OPENDUET_BROWSER_PATH` trỏ tới Chrome/Chromium | Có `playwright` 1.63 cài toàn cục, nhưng app không tải được nó (không có `node_modules`), và **không có Chromium** trên máy | `npm run install:browser` (cài playwright + tải Chromium), hoặc chỉ `OPENDUET_BROWSER_PATH` tới Chrome có sẵn. Đây là cài thêm thứ project liệt kê, nên cần bạn đồng ý. |
| Sandbox | Có lệnh `bwrap` | Không có `bwrap`. Kernel ở đây cho phép user namespace không đặc quyền (`unshare --user` chạy được), nên nhiều khả năng sẽ chạy sau khi cài. | `apt install bubblewrap` (cần bạn đồng ý). Lưu ý: runner GitHub `ubuntu-24.04` chặn user namespace không đặc quyền bằng AppArmor, nên trên CI test này nhiều khả năng vẫn không chạy được nếu không chỉnh host. |

Cả hai vẫn **SKIP** trong v4.3, không tính là PASS.

## 4. CI Node 18–22
Thêm `.github/workflows/ci.yml`: ma trận Node 18/20/22 trên `ubuntu-latest`, chạy `npm test`, quyền `contents: read`. Không đổi `engines`. **Chưa chạy trên GitHub**, nên tương thích Node 18/20 vẫn là UNKNOWN. Ở đây chỉ chạy được Node 22.24.0.

## Kết quả test (log thô trong `v4.3-evidence/`, chép nguyên văn trong REVIEW_FULL-v4.3.md)
| Chạy | Kết quả | Log |
|---|---|---|
| v4.2, toàn bộ (giữ từ vòng trước) | 62 test, 60 pass, 2 skip, 0 fail | `v4.2-evidence/v4.2_full_suite.log` |
| v4.3, toàn bộ (`node --test`) | 67 test, 65 pass, **2 skip**, 0 fail | `v4.3_full_suite.log` |
| Test v4.3 chạy trên code v4.2 (chép `redact.js` vào để file test nạp được) | 20 test, 17 pass, **3 fail**: R2b tích hợp (bước/summary/Fixer), R25 file lớn + không đọc được, R25 giới hạn tuỳ chọn | `v4.2_with_v4.3_tests.log` |
| Như trên, không chép `redact.js` | Cả file test không nạp được (thiếu module) | `v4.2_with_v4.3_tests_no-redact-module.log` |

Hai test PASS cả trên v4.2 là đúng thiết kế: unit test của `scrubSecrets` (module mới được chép vào) và test so kết quả search với cách cũ (chứng minh không đổi semantics).

## Finding còn mở
| # | Nội dung | Trạng thái | Cần gì |
|---|---|---|---|
| O1 | Test trình duyệt thật (Playwright + Chromium) | SKIP | Bạn đồng ý cài Chromium, hoặc cung cấp `OPENDUET_BROWSER_PATH` |
| O2 | Test sandbox (bubblewrap) | SKIP | Bạn đồng ý `apt install bubblewrap` trên máy test |
| O3 | Tương thích Node 18/20 | UNKNOWN | Chạy workflow CI (chưa push) |
| O4 | Test API Anthropic thật | DEFERRED (theo quyết định vòng 2) | Key thật, tốn tiền |
| O5 | TOCTOU symlink | DEFERRED | Chỉ rủi ro khi tiến trình khác đổi symlink trong repo cùng lúc |
| O6 | SSE nhiều dòng `data:` trong một event | DEFERRED | Provider hiện tại không dùng |
| O7 | Giá trị cho `OPENDUET_SEARCH_MAX_FILE_BYTES` | PROPOSED, chưa đặt | Kích thước file văn bản hợp lệ lớn nhất trong các repo bạn dùng |
| O8 | Search đồng bộ, tổng I/O theo kích thước repo | DEFERRED | Đổi sang bất đồng bộ (sửa vòng lặp gọi công cụ) |
| O9 | Lọc bí mật theo mẫu, có thể sót bí mật không nhãn | Giới hạn đã biết | — |

## File đã đổi
`redact.js` (mới, gom `safeReason` từ orchestrator và thêm `scrubSecrets`), `orchestrator.js`, `server.js`, `api-agent.js`, `test/hardening.test.js`, `.github/workflows/ci.yml` (mới), `README.md`, `package.json` (3.5.3). Diff: `v4.2-to-v4.3.diff`.
