# HGAO v1.0 → v1.0.1 — Báo cáo review

Ngày: 2026-12-23. Nguồn: hgao-v1.0.zip (SHA256 43eb774a2db658781db4620f046ddd33a49b8d1b7800e20c53b2c3fbfeb0775c).
Môi trường kiểm: Python 3.13, PostgreSQL 16 thật, Docker 29 thật (python:3.11-slim).

## Kết quả

| Lệnh | Kết quả |
|---|---|
| Venv chỉ có `pydantic` (không httpx/PyYAML/asyncpg) | 36 test: 29 OK, 7 skip (Docker/PG/httpx) — `review/test_offline_pydantic_only.log` |
| Venv đủ + `HGAO_TEST_DOCKER=1` + `HGAO_TEST_PG_DSN` | 36/36 OK, 0 skip — `review/test_full_live.log` |
| 23 test mới chạy trên mã v1.0 | 22 FAIL/ERROR (chứng minh lỗi có thật) — `review/new_tests_against_v1.0.txt` |
| `pip install .` | v1.0: lỗi "Multiple top-level packages"; v1.0.1: OK, lệnh `hgao` chạy |
| `cli.py demo` → `approve` | SUSPENDED → COMPLETED, steps_used=4, published=true |

## Lỗi theo mức độ

| Mã | Mức | Lỗi ở v1.0 | Sửa | Test |
|---|---|---|---|---|
| C1 | CRITICAL | `PostgresStore` chỉ có 4/12 method (thiếu get_run, update_run, gate...), lại là async trong khi runtime/gate/watchdog gọi store đồng bộ → không dùng được cho production như README nói | Viết đủ PostgresStore (asyncpg, giao dịch, khóa dòng); runtime tự await store sync/async; `WatchdogSweeper.asweep()`; `apply_migrations()` | `test_postgres_integration` (PG 16 thật) |
| C2 | HIGH | `import httpx` top-level (kéo theo từ workflow/cli) và `import yaml` → máy sạch lỗi ngay | Import lười; deps lõi chỉ còn pydantic, extras `llm/yaml/postgres` | `test_C2_offline_without_httpx_yaml_asyncpg` |
| H1 | HIGH | Phê duyệt HITL lưu theo tên node và không bị xóa → lần ghé sau (vòng lặp) chạy side-effect không cần duyệt | Phê duyệt chỉ dùng một lần (xóa sau khi node chạy) | `test_H1_hitl_approval_is_single_use` |
| H2 | HIGH | `resolve_gate` không điều kiện → hai lần duyệt đồng thời đều chạy side-effect | Compare-and-set `WHERE status='WAITING'`, duyệt + checkpoint + run trong một giao dịch | `test_H2_double_approval_cas`; PG: 5 duyệt đồng thời → đúng 1 thành công, side-effect 1 lần |
| H3 | HIGH | `resume_gate` không kiểm `expires_at` → duyệt được gate đã hết hạn nếu watchdog chưa quét | Kiểm hạn; quá hạn → EXPIRED + TIMED_OUT | `test_H3_expired_gate_cannot_be_approved` |
| H4 | HIGH | `resume_run` trên run SUSPENDED tạo gate trùng; trên run FAILED tự chạy lại | SUSPENDED → lỗi (dùng resume_gate); FAILED chỉ chạy lại với `retry_failed=True` | `test_H4_*` |
| H5 | HIGH | Checkpoint và update run là 2 lần ghi riêng; crash giữa chừng → resume dính UNIQUE(run_id, seq) mãi, run không cứu được | `commit_checkpoint` một giao dịch, seq tự tăng theo MAX(seq)+1 | `test_H5_*`, `test_H5b_resume_survives_v10_inconsistent_db`, PG `test_H5_*` |
| H6 | HIGH | Node `side_effect=True` vẫn retry khi lỗi (mặc định 3 lần) → side-effect lặp | Node side-effect chạy đúng 1 lần mỗi lượt ghé | `test_H6_*` |
| H7 | HIGH | `node_visits` không lưu → `max_visits` (loop cap) reset sau crash/HITL; khóa idempotency chỉ trong RAM | Lưu node_visits, executed_side_effects trong `__meta__`; `ctx.idempotency_key` ổn định | `test_H7_loop_cap_persists_across_crash` |
| H8 | HIGH | `SubprocessSandbox`: timeout chỉ giết con trực tiếp; tiến trình cháu giữ pipe làm treo; output đọc hết vào RAM | Process group riêng + SIGKILL cả nhóm, output ra file đọc có giới hạn, rlimit CPU/FSIZE/AS | `test_H8*` |
| H9 | HIGH | `DockerSandbox`: timeout chỉ giết CLI, container chạy tiếp; thiếu cap-drop, no-new-privileges, user; image có thể chèn tham số | `docker kill/rm` theo tên khi timeout, thêm hardening, kiểm tên image | `test_H9_*` (Docker thật) |
| H10 | HIGH | `LocalArtifactStore`: `run_id="../.."` ghi ra ngoài; `get_bytes` đọc mọi file:// | Allowlist run_id/ext, mọi đường dẫn bị giới hạn trong base_dir, ghi nguyên tử | `test_H10_*` |
| H11 | HIGH | Đưa `__meta__` vào initial_input (hoặc output model extra=allow) giả mạo `approved_gates` → bỏ qua HITL | Từ chối khóa dành riêng ở input, lọc khỏi output | `test_H11_*` |
| M1 | MEDIUM | Budget bước chỉ kiểm sau khi node chạy → node vượt trần vẫn gây side-effect | Kiểm trước khi chạy node | `test_M1_*` |
| M2 | MEDIUM | Router trả node không tồn tại → KeyError, run kẹt RUNNING | Run → FAILED rõ lý do | `test_M2_*` |
| M3 | MEDIUM | `idempotency_key` trùng → IntegrityError thô | Trả run đã có, không chạy lại | `test_M3_*` |
| M5 | MEDIUM | Watchdog đè gate vừa được duyệt (không CAS); `fromisoformat` vỡ với datetime từ PG | CAS + giao dịch; `parse_utc` | `test_M5_*`, PG test |
| M6 | MEDIUM | pyproject: `pip install` lỗi; script `hgao = cli:main` không được đóng gói | `py-modules`, `packages.find` | thử `pip install .` |
| M7 | MEDIUM | Bước duyệt gate bị tính vào budget_steps | seq tách khỏi step_count | `test_M7_*` |
| L1 | LOW | CLI không có lệnh crash recovery / từ chối gate; lỗi in traceback | Thêm `resume`, `reject`; mã thoát 2 | `test_L1_cli_end_to_end` |
| L3 | LOW | OpenAI router: KeyError khi phản hồi sai/thiếu tier, không retry, `api_key` lộ qua thuộc tính công khai | Lỗi `LLMRouterError` rõ ràng, retry 429/5xx, repr ẩn key, `from_env()` | `test_L3_*` (server giả lập) |
| L4 | LOW | Mermaid vỡ khi tên có ký tự đặc biệt; token của lần thử lỗi không được tính | Escape; cộng token khi fail | — / gián tiếp |

## Còn UNKNOWN / chưa làm

- `OpenAICompatibleRouter` với API thật (OpenAI/vLLM/Ollama): chỉ test bằng HTTP server giả lập cục bộ.
- Chưa có lease/heartbeat: hai worker cùng `resume` một run RUNNING có thể chạy node hai lần. Side-effect cần dùng `ctx.idempotency_key` phía hệ thống ngoài.
- Crash sau side-effect nhưng trước checkpoint vẫn chạy lại node khi resume (giới hạn cố hữu, không có outbox).
- `SubprocessSandbox` không cô lập mạng/filesystem; tiến trình gọi `setsid()` thoát được khỏi nhóm. Chỉ dùng DockerSandbox cho mã không tin cậy.
- Chưa có adapter Postgres cho LongTermMemory; SQLite LTM thiếu cột `created_at` so với migration.
- `ProgressiveToolRegistry.call` không validate tham số theo `json_schema`.
- Các biến `.env.example` ngoài HGAO_SQLITE_PATH / HGAO_LLM_* chưa được mã đọc.
- Chưa chạy trên Windows/macOS (rlimit, process group là POSIX).

## Thay đổi API (tương thích ngược ở mức gọi thông thường)

- Store phải có thêm: `commit_checkpoint`, `suspend_at_gate`, `resolve_gate_atomic`, `get_run_by_idempotency_key`. `resolve_gate` trả `bool`.
- `ActionGate` không còn ghi gate; tham số `gate_store` giữ lại nhưng không dùng.
- `RunResult.state` không còn chứa `__meta__`.
- `resume_run(run_id, retry_failed=False)`, `resume_gate(..., now=None)`; `SandboxResult.truncated`.
