# HGAO v1.1.0 — Hybrid Graph–Actor Orchestrator

Khung điều phối tác tử (agent orchestration) kết hợp ưu điểm của các hệ chính thống và repo GitHub mã nguồn mở:

- **Đồ thị trạng thái xác định + vòng lặp có trần** (như LangGraph / CrewAI Flows) nhưng giữ API mỏng bằng Pydantic (như `pydantic-ai`).
- **Tách 3 tầng dữ liệu:** `ExecutionState` ngắn hạn (delta JSON patch + snapshot định kỳ) ≠ `ArtifactStore` (SHA-256 URI) ≠ `LongTermMemory` (TTL, kiểu `Mem0`).
- **HITL ActionGate kiểm tra kiểu hai đầu** (`suspend_schema` / `resume_schema` như Mastra) kèm **Watchdog** quét run bị treo (`STALE`), gate quá hạn (`EXPIRED`) và lease hết hạn.
- **Progressive Tool Loading** (kiểu `Pi`/`OpenCode`) để giữ chi phí fixed token nền tối thiểu; tham số được validate theo JSON Schema trước khi gọi.
- **Code-in-Sandbox** cô lập (kiểu `smolagents`/`OpenHands`) với giới hạn thời gian và biến môi trường tối thiểu; `SubprocessSandbox` tự tắt mạng bằng `unshare --net` khi hệ thống cho phép.
- **Code-as-Source-of-Truth:** workflow viết bằng Python/YAML trong Git; topology xuất ra JSON/Mermaid chỉ đọc.

## Cài đặt

Python 3.11+. Lõi chỉ cần `pydantic`; `httpx`, `PyYAML`, `asyncpg` là tùy chọn (import lười).

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e .                    # chỉ lõi (pydantic) — đủ cho test offline + demo
pip install -e ".[llm,yaml,postgres]"   # thêm OpenAICompatibleRouter, YAML DSL, PostgresStore
pip install -e ".[dev]"             # mọi thứ để chạy toàn bộ test
```

## Chạy nhanh

```bash
scripts/check.sh                       # toàn bộ test, chỉ in lỗi
python3 -m unittest discover -s tests -v

python3 cli.py demo                     # research -> review -> HITL gate (SUSPENDED)
python3 cli.py gates                    # gate đang WAITING
python3 cli.py approve GATE_ID --reviewer dev --note OK
python3 cli.py reject GATE_ID           # từ chối -> run FAILED
python3 cli.py resume RUN_ID            # crash recovery cho run RUNNING/PENDING (nhận lease)
python3 cli.py watchdog                 # gate quá hạn -> EXPIRED/TIMED_OUT, báo run treo + lease hết hạn
python3 cli.py outbox [--status PENDING]                 # xem transactional outbox
# --drain currently returns BLOCKED until an external delivery adapter is configured
python3 cli.py topology --format mermaid
python3 cli.py config                   # cấu hình hiện tại từ env (API key bị che)
```

Backend mặc định: SQLite tại `$HGAO_SQLITE_PATH` hoặc `.hgao_data/hgao.db`. Đặt `HGAO_POSTGRES_DSN` (hoặc `--dsn`) là CLI tự dùng Postgres:

```bash
export HGAO_POSTGRES_DSN=postgresql://postgres@localhost:5432/hgao
python3 cli.py migrate                  # áp migrations/001 + 002
python3 cli.py demo                     # chạy trên Postgres
```

Mã thoát 2 khi gate/run không hợp lệ hoặc mất lease (`LeaseLost`).

### Test với hạ tầng thật (tự bỏ qua nếu không đặt biến)

```bash
HGAO_TEST_DOCKER=1 scripts/check.sh                                         # DockerSandbox, cần Docker daemon
HGAO_TEST_PG_DSN=postgresql://postgres@127.0.0.1:5432/postgres scripts/check.sh   # PostgresStore + PostgresMemoryStore, cần quyền CREATE DATABASE
```

## Chuyển sang Production

1. `psql "$DSN" -f migrations/001_init_postgres.sql` rồi `psql "$DSN" -f migrations/002_lease_outbox.sql` (hoặc `cli.py migrate`, hoặc `await PostgresStore(dsn).apply_migrations(path)` cho từng file).
2. `pip install -e ".[llm,postgres]"`.
3. Store: `st = PostgresStore(dsn); await st.connect()` rồi truyền `st` vào `GraphRuntime` (runtime tự await).
   Watchdog với Postgres: `await WatchdogSweeper(st).asweep()` (bản `sweep()` chỉ cho SQLite).
   PostgresStore yêu cầu `run_id`/`gate_id` dạng UUID (đúng schema).
4. LLM: `OpenAICompatibleRouter.from_env()` đọc `HGAO_LLM_BASE_URL`, `HGAO_LLM_API_KEY`, `HGAO_LLM_MODEL_FAST`, `HGAO_LLM_MODEL_REASONING`.
5. Sandbox mã không tin cậy: `DockerSandbox` (network none, read-only, cap-drop ALL, user nobody, kill container khi timeout).
   `SubprocessSandbox` KHÔNG phải ranh giới bảo mật filesystem; từ v1.1.0 nó tắt mạng bằng `unshare --net` khi có quyền và khai báo trung thực qua `SandboxResult.network_isolated`.

Mọi biến `HGAO_*` trong `.env.example` nay đều được `hgao.config.HGAOSettings.from_env()` đọc (kể cả `HGAO_DB_BACKEND`, `HGAO_ARTIFACT_DIR`, `HGAO_TRACE_PATH`, `HGAO_SANDBOX_MODE`, `HGAO_SWEEP_INTERVAL_SEC`, `HGAO_LEASE_TTL_SEC`, `HGAO_WORKER_ID`, `HGAO_SANDBOX_NETWORK_NONE`).

## Hợp đồng an toàn

- Phê duyệt HITL chỉ dùng được một lần; duyệt trùng/đồng thời bị chặn (compare-and-set); gate quá hạn không duyệt được.
- Checkpoint và cập nhật run ghi trong một giao dịch. Node `side_effect=True` không bị retry.
- **Lease/heartbeat (v1.1.0):** mỗi lần `start`/`resume_run` nhận lease của worker (`HGAO_LEASE_TTL_SEC`, mặc định 30s) và heartbeat gia hạn định kỳ. Hai worker không thể cùng chạy một run; worker mất lease nhận `LeaseLost` và mọi lần ghi đều bị chặn trong cùng giao dịch. Lease hết hạn → worker khác takeover an toàn qua `resume_run`.
- **Transactional outbox (v1.1.0):** node `side_effect=True` ghi outbox cùng giao dịch với checkpoint. Claim có lease và fencing token; claim `IN_FLIGHT` hết hạn được reclaim sau crash, và worker cũ không thể ACK claim mới. `OutboxDispatcher(store, handler).drain()` chỉ an toàn khi được gọi với delivery handler thực sự; phía nhận phải dùng `record["idempotency_key"]` để chống trùng. CLI `outbox --drain` bị BLOCKED vì hiện chưa có external delivery adapter; không được coi việc in stdout là delivery.
- Crash sau side-effect nhưng trước checkpoint vẫn có thể chạy lại node khi resume — hãy dùng `ctx.idempotency_key` / outbox ở hệ ngoài.
- Watchdog chỉ báo cáo; không tự resume. Run có `lease_expired_runs` trong báo cáo là ứng viên an toàn để takeover thủ công.

## Giới hạn đã biết

- `OpenAICompatibleRouter` mới test với HTTP server giả lập cục bộ (chưa có API key thật trong môi trường kiểm); giao diện chuẩn OpenAI-compatible nên chạy được với OpenAI/vLLM/Ollama thật. Có thêm `system` prompt, timeout theo tier, `extra_body` và `ahealth()`.
- `SubprocessSandbox` không cô lập filesystem; tiến trình gọi `setsid()` thoát được khỏi process group. Chỉ dùng DockerSandbox cho mã không tin cậy. Tắt mạng bằng `unshare` cần CAP_SYS_ADMIN; không có quyền thì `network_isolated=False`.
- Chưa chạy trên Windows/macOS (rlimit, process group, unshare là POSIX).

## Lịch sử phiên bản

- **v1.1.0** — Hoàn thiện các hạng mục UNKNOWN của v1.0.1: lease/heartbeat + `LeaseLost`, transactional outbox + `OutboxDispatcher`, `PostgresMemoryStore` và cột `created_at` cho SQLite LTM, validate tham số tool theo JSON Schema, `HGAOSettings` đọc toàn bộ biến môi trường và CLI dùng được cả Postgres (lệnh `migrate`, `outbox`, `config`), `SubprocessSandbox` tắt mạng bằng `unshare` khi có quyền, `OpenAICompatibleRouter` thêm system prompt/timeout theo tier/`ahealth()`, migration `002_lease_outbox.sql`. Xem `REVIEW.md`.
- **v1.0.1** — Sửa các lỗi C1/H1–H11/M1–M7/L1/L3/L4 của v1.0 (PostgresStore đầy đủ, CAS gate, checkpoint nguyên tử, sandbox hardening...). Xem `REVIEW-v1.0.1.md` trong gói này.
