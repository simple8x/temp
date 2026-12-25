# OpenDuet Dots v4.2 (3.5.2): xử lý review độc lập vòng 2 của v4.1

Phạm vi: chỉ 3 điểm review vòng 2 yêu cầu, áp dụng quyết định của chủ hệ thống: giữ 4096 nhưng tính theo byte UTF-8, giữ 20 file, mock/shell không chiếm suất, `OPENDUET_TRUST_PROXY` mặc định tắt. Không đổi kiến trúc. Chưa push hay deploy.

## Theo từng phát hiện
| # | Phát hiện vòng 2 | Trạng thái | Chi tiết |
|---|---|---|---|
| R1b | `performStep` gọi thẳng (không qua `runStep`) mà ném lỗi thì bước vẫn có thể treo ở `running` | CONFIRMED-FIXED | Thân hàm cũ đổi tên thành `executeStep`. `performStep` giờ tự bọc try/catch và gọi `endStepOnError`. Hàm này chỉ kết thúc bước chưa kết thúc (`failed`, hoặc `stopped` nếu run đã dừng), nên khi lỗi đi qua cả `performStep` lẫn `runStep` chỉ ghi một dòng `[Lỗi]`. Trong code hiện tại chỉ `runStep` gọi `performStep`; đây là phòng thủ cho lời gọi trực tiếp, đúng như review nói. |
| R2b | Lỗi nhánh research đưa vào prompt chưa được làm sạch (đường dẫn, key, URL, lỗi provider) | CONFIRMED-FIXED | `safeReason()`: lỗi hệ thống có `code` (ENOENT, EACCES, ECONNRESET…) đổi thành lý do cố định. Còn lại thì bỏ URL (`<url>`), đường dẫn Unix/Windows/`~` (`<đường dẫn>`), `key=…`, `token:…`, `password:…`, `Authorization: Bearer …`, `x-api-key: …`, mọi chuỗi liền ≥ 24 ký tự giống key/token (`***`), rồi cắt ở 200 ký tự. Chỉ bản đã làm sạch vào prompt; lỗi đầy đủ chỉ ghi ở log server (`console.error`). Đây là lọc theo mẫu, không bảo đảm bắt được mọi dạng bí mật (vd key ngắn hơn 24 ký tự không có nhãn). |
| R14b | Giới hạn 4096 đếm đơn vị UTF-16, không phải byte; schema của các công cụ file khác thiếu `maxLength` | CONFIRMED-FIXED | Runtime dùng `Buffer.byteLength(raw, 'utf8') > 4096`; hằng số đổi tên thành `MAX_PATH_BYTES`. `maxLength: 4096` có trong schema của `read_file`, `write_file`, `edit_file`, `delete_file`, `read_files`. Lưu ý: `maxLength` của JSON Schema đếm ký tự, nên schema chỉ là gợi ý cho model; runtime mới chặn chính xác theo byte. |
| R25 | `search` đọc toàn bộ nội dung mọi file để tìm, rồi mới phân trang kết quả (vấn đề tài nguyên, không phải lỗ hổng đọc ngoài repo) | DEFERRED | Sửa cần đặt trần kích thước file khi search, tức là thêm một con số mới mà bạn chưa chọn. Rủi ro: repo có file văn bản rất lớn (log, dump) làm search chậm và tốn RAM. Kết quả trả về vẫn bị chặn ở 30 000 ký tự. |

Các quyết định khác của vòng 2 giữ nguyên trạng thái: TOCTOU symlink, Node 18–22 CI, test trình duyệt thật, test Anthropic thật đều DEFERRED. Điều kiện rủi ro TOCTOU: chỉ khi một tiến trình khác (vd agent CLI chạy song song trên cùng thư mục) đổi symlink đúng lúc agent API đang kiểm tra rồi mở file.

## Test (log thô trong `v4.2-evidence/`, và chép nguyên văn trong REVIEW_FULL-v4.2.md)
| Chạy | Kết quả | Log |
|---|---|---|
| v4.1, toàn bộ | 58 test, 56 pass, 2 skip, 0 fail | `v4.1_full_suite.log` |
| v4.2, toàn bộ (`node --test`) | 62 test, 60 pass, 2 skip, 0 fail | `v4.2_full_suite.log` |
| Test unit v4.2 chạy trên code v4.1 | 26 test, 22 pass, **4 fail** (R1b, R2b ×2, R14b) | `v4.1_with_v4.2_tests.log` |

Test mới:
- **R1b:** gọi thẳng `performStep` với key đã bị xoá → `failed`, có `[Lỗi]`, `finishedAt`. Qua `runStep` chỉ ghi một dòng lỗi. Run đã dừng → `stopped`.
- **R2b:** 7 mẫu (key `sk-…`, đường dẫn Unix/Windows/`~`, URL có token, Bearer, `password:`/`x-api-key:`) không lọt ra ngoài; thông báo thường được giữ nguyên; độ dài ≤ 200 ký tự.
- **R2b research:** nhánh ném lỗi chứa key, đường dẫn và URL → prompt tổng hợp không chứa phần nào trong đó.
- **R14b:** ASCII 4096 byte qua, 4097 bị chặn; `é` 2048 ký tự (4096 byte) qua, 2049 bị chặn; emoji 1025 ký tự (2050 đơn vị JS nhưng 4100 byte) bị chặn. Schema của 5 công cụ có `maxLength`.

2 test vẫn SKIP (trình duyệt Dot cần Playwright, sandbox cần bubblewrap). Chỉ chạy trên Node 22.24.0.

## File đã đổi
`orchestrator.js`, `api-agent.js`, `test/hardening.test.js`, `package.json` (3.5.2), `README.md` (tiêu đề). Diff: `v4.1-to-v4.2.diff`.
