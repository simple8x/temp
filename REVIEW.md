# HGAO v1.0.1 → v1.1.0 — Báo cáo hoàn thiện các hạng mục UNKNOWN

Ngày: 2026-12-23. Nguồn: hgao-v1.0.1.zip (bản đã sửa các lỗi C/H/M của v1.0).
Môi trường kiểm: Python 3.12, PostgreSQL 16 thật (cài trong sandbox, cổng 5433), Docker không có trong sandbox.

## Kết quả

| Lệnh | Kết quả |
|---|---|
| `python -m unittest discover -s tests` (venv đủ deps + `HGAO_TEST_PG_DSN` trỏ PG 16 thật) | **51 test: OK, 2 skipped** (Docker — sandbox không có Docker daemon) |
| Test mới `tests/test_v110_completion.py` | 11 test OK (lease, outbox, settings, tool validate, LTM migration, sandbox flag, PostgresMemoryStore) |
| `pip install .` + lệnh `hgao demo` | OK |
| CLI SQLite: `demo → gates → approve → outbox --status DONE` | SUSPENDED → COMPLETED (steps_used=4, published=true), outbox DONE |
| CLI Postgres thật: `migrate → demo → approve → outbox --drain → watchdog` | migrate 001+002 OK; SUSPENDED → COMPLETED; outbox giao 1 bản ghi; watchdog sạch |

## Đã hoàn thiện (trước đây nằm ở mục "UNKNOWN / chưa làm")

| Hạng mục v1.0.1 ghi UNKNOWN | v1.1.0 đã làm | Test |
|---|---|---|
| Chưa có lease/heartbeat: hai worker cùng `resume` một run RUNNING có thể chạy node hai lần | Lease CAS trên `workflow_runs` (`lease_owner`, `lease_expires_at`, `heartbeat_at`); runtime nhận lease khi `start`/`resume_run`, heartbeat gia hạn định kỳ (`HGAO_LEASE_TTL_SEC`, mặc định 30s); mất lease → `LeaseLost`, mọi commit đều kiểm `lease_owner` trong cùng giao dịch; watchdog báo `lease_expired_runs` để takeover an toàn. Migration `002_lease_outbox.sql`; SQLite tự migrate DB cũ | `test_two_workers_cannot_run_same_run_concurrently`, `test_lease_takeover_after_expiry`, `test_watchdog_reports_lease_expired_runs` |
| Crash sau side-effect nhưng trước checkpoint vẫn chạy lại node (giới hạn cố hữu, không có outbox) | **Transactional outbox**: node `side_effect=True` ghi bản ghi outbox cùng giao dịch với checkpoint (UNIQUE run_id+idempotency_key); `OutboxDispatcher.drain()` giao ít nhất một lần kể cả sau crash, khóa idempotency ổn định; handler lỗi → bản ghi quay lại PENDING | `test_outbox_written_atomically_and_dispatched_once`, `test_outbox_survives_crash_between_side_effect_and_dispatch`, `test_outbox_handler_failure_returns_to_pending` |
| Chưa có adapter Postgres cho LongTermMemory; SQLite LTM thiếu cột `created_at` | Thêm `PostgresMemoryStore` (async, dùng chung pool với PostgresStore được); SQLite LTM thêm cột `created_at` + tự migrate/backfill DB v1.0.x; schema hai backend khớp nhau (test_L4 mở rộng gồm cả `run_outbox`) | `TestPostgresMemoryLive.test_put_recall_ttl_and_created_at`, `TestSQLiteMemoryMigration` |
| `ProgressiveToolRegistry.call` không validate tham số theo `json_schema` | Validate type/required/enum/additionalProperties (kể cả lồng nhau trong object/array); lỗi rõ ràng qua `ToolArgumentError`; thêm `validate()` và `acall()` cho tool async | `TestToolValidation` (4 test) |
| Các biến `.env.example` ngoài `HGAO_SQLITE_PATH`/`HGAO_LLM_*` chưa được mã đọc | Module mới `hgao/config.py` (`HGAOSettings.from_env()`) đọc toàn bộ biến; CLI dùng settings cho backend/trace/lease/watchdog, tự nhận diện Postgres khi có `HGAO_POSTGRES_DSN`; thêm lệnh `config`, `migrate`, `outbox` | `TestSettings` (2 test) + CLI PG thật ở trên |
| `SubprocessSandbox` không cô lập mạng | Tự chạy trong network namespace bằng `unshare --net --fork` khi có quyền (`HGAO_SANDBOX_NETWORK_NONE`, mặc định bật); khai báo trung thực qua `SandboxResult.network_isolated` | `TestSandboxNetworkFlag` (trong sandbox này unshare bị chặn quyền → `network_isolated=False`, không nói dối) |
| `OpenAICompatibleRouter` với API thật: chỉ test bằng server giả lập | Bổ sung `system` prompt, `tier_timeouts`, `extra_body`, `ahealth()` (GET /models); vẫn tuân thủ chuẩn OpenAI-compatible. Chưa test với API thật vì môi trường kiểm không có API key — cần kiểm lại khi có key (OpenAI/vLLM/Ollama) | Server giả lập cũ vẫn xanh; `ahealth` dùng được để probe endpoint thật |

## Thay đổi API (tương thích ngược ở mức gọi thông thường)

- Store (SQLite + Postgres) có thêm: `acquire_lease`, `renew_lease`, `release_lease`, `lease_expired`, `enqueue_outbox`, `claim_outbox`, `mark_outbox_done`, `mark_outbox_failed`, `list_outbox`.
- `commit_checkpoint`/`suspend_at_gate`/`resolve_gate_atomic`/`update_run` nhận thêm tham số tùy chọn `expect_lease_owner` (và `outbox` cho commit_checkpoint); store cũ không có lease vẫn chạy được (runtime tự bỏ qua).
- `GraphRuntime(..., worker_id=..., lease_ttl_sec=..., heartbeat_sec=...)`; ngoại lệ mới `LeaseLost` (`hgao.core.LeaseLost`); dispatcher mới `OutboxDispatcher` (`hgao.core.runtime.OutboxDispatcher`).
- `WatchdogSweeper` báo cáo thêm `lease_expired_runs`; CLI `watchdog` in trường này.
- `SandboxResult.network_isolated`; `SubprocessSandbox(..., network_none=True)`.
- `OpenAICompatibleRouter.complete(..., system=None)`, `tier_timeouts`, `extra_body`, `ahealth()`; `MockLLMRouter.complete` cũng nhận `system`.
- `ProgressiveToolRegistry.validate()/acall()`; lỗi tham số qua `ToolArgumentError`.
- Lệnh CLI mới: `config`, `migrate`, `outbox [--drain]`; cờ `--dsn`/`--backend`.
- Cần áp migration `002_lease_outbox.sql` cho Postgres hiện hữu (idempotent, `IF NOT EXISTS`).

## Còn lại / giới hạn

- `OpenAICompatibleRouter` với API thật vẫn chưa được kiểm vì không có API key trong môi trường này; đã có `ahealth()` để probe nhanh khi có endpoint thật.
- DockerSandbox test thật bị bỏ qua trong sandbox này (không có Docker daemon); bộ test cũ `test_H9_*` vẫn nguyên vẹn để chạy ở máy có Docker.
- `SubprocessSandbox` vẫn không cô lập filesystem; `setsid()` thoát process group; tắt mạng bằng unshare cần CAP_SYS_ADMIN.
- Chưa chạy trên Windows/macOS (rlimit/process group/unshare là POSIX).
- Watchdog vẫn chỉ báo cáo, không tự resume — lease hết hạn là tín hiệu để vận hành takeover bằng `cli.py resume`.
