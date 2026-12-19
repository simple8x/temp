# AIOS E-2: Implementation Work Order v1.0 (audit nhất quán theo source)

- Ngày: 2026-12-19, khoảng 14:00 UTC. Người lập: Claude, theo hai yêu cầu của owner (yanhul): 13:32:02Z (`cmsg_014ehEH3SYmgzYMmC9DZmJPSDzUDadKzJriszm6iUvRXjg`) và bản sửa 13:38:36Z (`cmsg_014ehEH3SYmgzYMmC9DZmJPSSHxe4q2Mdm7obJcaDPCaWK`, 8 điểm sửa). Nền: contract v1.3.3 cộng `CONTRACT_v1.3.3_ERRATA.md` (E-01..E-13) cùng thư mục.
- Đi kèm: `CONTRACT_v1.3.3_ERRATA.md`; `dag/edges.csv` (71 cạnh có loại), `dag/cycle_check.py`, `dag/cycle_check.out`, `dag/cycle_check_unsplit_wp7.out`; `t-site/` (script AST, kết quả ở `e0eabdd` và `63ab4b1`); `sources/` (nguyên văn tin nhắn owner, ref và blob của repo); `SHA256SUMS.txt`.
- **Chế độ CHỈ ĐỌC.** Không sửa source, registry, branch, issue, PR hay trạng thái blocker. Không merge, deploy, cấp credential hay tạo provider effect. Không dùng `git_safe`. Không chạm R3, PR #199. Không chạy probe mới; mọi runtime được dẫn chiếu đều là container.
- **Tài liệu này không phải authorization triển khai.** Mục §9 trả lời việc nào được phép bắt đầu.

## 0. Nguồn, SHA và những gì không truy cập được

### 0.1 Repository (đọc từ clone công khai, chỉ đọc)

| Ký hiệu | Ref | SHA |
|---|---|---|
| `M` | `refs/heads/main` | `e0eabdd148012f74e206dbfd948b66304de4d4f1` (Merge PR #194, 2026-12-13) |
| `E` | `refs/heads/remediation/e2-strip-provider-env-20261219` | `63ab4b1052a8a60397ba53b81fc4e0d982e91649` |
| `R3` | `refs/heads/claude/harness-b0-b1` (frozen baseline, không dùng làm base) | `48e6bb8f13462f7df536495f0e5cc732dc171e99` |
| #199 head | `refs/pull/199/head` (FROZEN) | `8e651b94fcc80ee0d889b9b5563998ecde133fff` |
| #199 merge ref | `refs/pull/199/merge` (GitHub tự dựng, không phải commit của tác giả) | `bcd7c22c2a29602ecf95f25424921d9d7981b424` |
| #199 audit SHA | commit được nhắc trong subject của head ("B09 audit @885cbf9b") | `885cbf9b79b77bffcbbaa261669a06900e4f7968` |
| #200 head | `refs/pull/200/head` | `efe093c9d02667c35d4f0c7114003aeff08d50fb` |

Ba SHA của #199 là ba đối tượng khác nhau. Tài liệu này không dùng SHA nào của #199 làm base và không suy kết quả từ SHA này sang SHA kia.

`git diff --stat M E`: chỉ `core/process_env.py` (+10/−5) và `tests/test_process_env_provider_filter.py` (+65). Blob của các file được trích đều trùng giữa `M` và `E` trừ `core/process_env.py` (`M` `837791a2`, `E` `3d9b024f`). `core/effect_authority.py` khác giữa `R3` (`bea674ff`) và `M`/`E` (`e78d5168`). Chi tiết: `sources/REPO_REFS_AND_BLOBS.txt`.

Dòng mã được trích trong tài liệu này (mình đọc lại lần này tại `E`, CONFIRMED [src]):

| File:dòng @`E` | Blob | Nội dung kiểm được |
|---|---|---|
| `core/process_env.py:13-26` | `3d9b024f` | denylist 2 tên + tiền tố `AIOS_PROVIDER_` |
| `adapters/bounded_process.py:380-408` | `b12170d7` | `run_bounded` → `env=child_process_environment(env)` (dòng 408) |
| `core/agent_repair_worker.py:98-124, 126-131` | `d117c864` | `_safe_path` lexical; `_git` gọi `subprocess.run` trực tiếp, không qua `run_bounded` |
| `core/repository_patch_adapter.py:62, 126, 151-170, 222-229` | `25686a5c` | `_safe_repo_path` trong `register`; `_require_clean_base` gọi Git trực tiếp; `signer` lấy từ env (223); `create_effect` (225) **trước** `register` (229) |
| `scripts/ci_repair_apply_attempt.py:80-92, 106-120` | `c9b66c05` | process apply đọc `AIOS_PROVIDER_SIGNING_KEYS`, `AIOS_PROVIDER_KEYRING`; áp lần lượt mọi proposal trong cùng process |
| `core/effect_authority.py:551-559, 639-646, 1009-1022` | `e78d5168` | retry keyring HMAC qua `AIOS_RETRY_ISSUER_KEYRING`; chọn Ed25519 khi provider ∈ `ED25519_REQUIRED_PROVIDERS`, ngược lại nhánh HMAC |
| `core/provider_ed25519.py:33` | `30a6a239` | `ED25519_REQUIRED_PROVIDERS = frozenset({"minimind"})` |
| `core/repair_reconcile.py:104-110` | `c56918e3` | promotion `repo_patch` từ chối receipt HMAC |
| `tests/test_m6_process_adapter.py:40-49` | `6ec8935d` | child tự ký receipt bằng `ProviderReceiptSigner` (hồi quy R2 trên `E`) |
| `.github/workflows/ci-autonomous-repair.yml:40-47, 138, 150, 187-188, 234, 264, 276, 354, 396, 478` | `5dacd97b` | `${{ false && … }}` ở propose1; `if: false` ở mọi job còn lại; secret trong `env:` của step |

### 0.2 Tài liệu

| Ký hiệu | Đường dẫn (dưới `/mnt/project-files/`) | sha256 (đầu) | Ghi chú |
|---|---|---|---|
| [ODR] | `audits/e2-v2.1-arch-review-20261219/ODR_v1.1.md` | `cdd92d7e` | ghi lại tin nhắn owner `cmsg_…PV95rN8f…` 11:38:47Z |
| [MX11] | `audits/e2-v2.1-arch-review-20261219/DEPENDENCY_MATRIX_v1.1.md` | `1fa6ce27` | |
| [CTR] | `audits/f7-b09-contract-v1.3.3-20261219/AIOS_F7_B09_ARCH_CONTRACT_v1.3.3_CLAUDE.md` | `0734f675` | có khi mình đọc (13:31Z) |
| [CTR132] | `audits/chatgpt-blocker-audit-20261219/AIOS_F7_B09_ARCH_CONTRACT_v1.3.2_CLAUDE.md` | `e7878bac` | |
| [DES] | `audits/e2-v2-design-20261219/v1.0/E2_V2_REMEDIATION_DESIGN_v1.0.md` | `703fc08d` | |
| [E2V] | `audits/e2-verify-20261219/REPORT.md` | `69e55355` | |
| [AR] | `audits/e2-v2.1-arch-review-20261219/ARCH_REVIEW_REPORT.md` | `6ac7e780` | |
| [WP0R] | `audits/chatgpt-blocker-audit-20261219/WP0_v1.0_CLAUDE_REVIEW.md` | `132c78ad` | |
| [S13] | `audits/e2-work-order-v1.0-20261219/sources/USER_SPEC_v1.3.md` | `bbbe5b6a` | nguyên văn tin nhắn owner `cmsg_014ehEH3SYmgzYMmC9DZmJPS4AeKoeoSpXgF85Rj2Sr4LP` 03:51:40Z |
| [S132] | `…/sources/USER_SPEC_v1.3.2.md` | `038ca8c0` | nguyên văn tin nhắn owner `cmsg_014ehEH3SYmgzYMmC9DZmJPSUZdv6Ae7DhXEe2Y7fky5P5` 04:33:32Z |
| [REG] | `…/sources/USER_BLOCKER_REGISTRY_v0.1.md` | `2962c739` | nguyên văn tin nhắn owner `cmsg_014ehEH3SYmgzYMmC9DZmJPS5Vv7qw44Kjr5PT5pqF9W65` 04:55:22Z; tự ghi "WORKING DRAFT — chưa được user phê duyệt" |
| [WP0] | WP0 Architecture Contract v1.0, toàn văn trong tin nhắn owner `cmsg_014ehEH3SYmgzYMmC9DZmJPSH57KSePje7HDzvM3D6v4kx` 04:37:16Z | không có file, không SHA | tự ghi "DRAFT — NOT ACCEPTED"; trích theo số mục (§) |

Dòng trong [S13], [S132], [REG] tính cả dòng chú thích đầu file.

### 0.3 Không truy cập được (UNKNOWN, không dựng lại)

| Nguồn owner nhắc | Đã tìm | Kết quả |
|---|---|---|
| "Dependency Matrix v1.3" | `find /mnt/project-files/ -iname '*matrix*'`; `grep -ri 'matrix v1.3'`; `uploads/hearth/` (3 file: 1 diff, 2 script Python, kiểm bằng `file`); timeline tới 02:39Z | **UNKNOWN**. Bản cao nhất có: [MX11] và [CTR] §15A (cùng tập cạnh). Mọi cột "Matrix v1.3" dưới đây ghi UNKNOWN |
| "Owner decision docket" | như trên, `grep -ri docket` | **UNKNOWN**. Mình dùng các quyết định owner có nguyên văn: [S13] §2, [S132] §2, tin nhắn ODR 11:38:47Z |
| "WP0 Contract" bản sau v1.0 | timeline, `audits/` | **UNKNOWN**. Chỉ có [WP0] v1.0 (DRAFT) và [WP0R] |
| Gemini v1.2, v1.3.1 | như [CTR] §1 | UNKNOWN |
| Native runner, kernel/systemd/polkit của runner | không có | UNKNOWN; không có năng lực native trong phiên này |
| Trạng thái vá CVE-2026-100019 của kernel runner thật | không có output native; Ubuntu: chỉ đọc USN-9191-1 | UNKNOWN (errata E-03) |
| cve.org record | cần JavaScript | UNKNOWN; dùng OSV và Debian tracker [web] |

### 0.4 Nhãn

- **OWNER-APPROVED**: nguyên văn quyết định của owner, ở [S13] §2 ("đã chốt — không mở lại"), [S132] §2 ("không mở lại"), hoặc bốn câu trả lời ODR (OD-1..OD-4) và NR-1..NR-5. Owner viết "Tôi đề xuất các câu trả lời… Đây là hướng sửa contract, chưa phải authorization triển khai": nhãn này chỉ có nghĩa **hướng contract đã được owner chọn**, không phải quyền triển khai. Các ràng buộc trong tin nhắn task 13:32:02Z ghi là **TC-n** (owner nêu lại, khớp với quyết định đã có, không thêm quyết định mới).
- **PROPOSED**: của reviewer (Claude, GPT, Gemini) hoặc của văn bản tự ghi DRAFT.
- **UNKNOWN / CONFLICT / DEFERRED / STALE**: như [CTR].
- Bằng chứng: [src] đọc mã tại SHA; [ctr] container (CONTAINER-REPRODUCED); [web] nguồn công khai; [native] chưa có.
- Sẵn sàng (theo yêu cầu 13:38:36Z): **READ-ONLY-PREP** = làm được ngay, chỉ đọc, không đổi repo, không cần authorization triển khai (vẫn cần owner yêu cầu); **CONDITIONAL** = chỉ còn chờ quyết định owner và authorization; **BLOCKED** = chờ WP khác, native runner, workstream chưa có, hoặc CONFLICT chưa giải.

## 1. Kết luận

1. **Không task triển khai nào đang được authorize.** Mọi nguồn owner đều nói rõ điều này: [ODR] dòng 4 và NR-5 (dòng 76); [S13] dòng 42; [WP0] §14 ("WP1-Spec… WP2–WP8: NOT AUTHORIZED"); [CTR] dòng 683 (IMPLEMENTATION_AUTHORIZED "chưa đạt với mọi WP").
2. **Có 22 phát hiện nhất quán** (§2), gồm 5 phát hiện mới từ bản sửa 13:38:36Z (F-18..F-22). Đáng chú ý nhất: yêu cầu "kernel có fix" của contract không đo được (F-18); bước diệt theo TID không chạy được trên kernel < 6.9 (F-19); WP7 gộp có vòng (F-20).
3. **Kiểm vòng:** 71 cạnh, 46 nút, sắp topo đủ 46 nút, **không có chu trình** (`dag/cycle_check.out`). Nếu không tách WP7 thì có chu trình `WP7-MB1 ↔ WP7-MB3` (`dag/cycle_check_unsplit_wp7.out`). Nếu RM-D2 chọn biến thể `process_observation` thì RM-K1 bị kéo ra sau WP6 (F-05).
4. **Không task nào ở mức CONDITIONAL chỉ chờ authorization:** mỗi task triển khai mức 0 còn chờ ít nhất một quyết định owner (§7).
5. **Việc làm được ngay mà không cần authorization triển khai** (READ-ONLY-PREP, §6): T-SITE (đã lập bản đầu trong `t-site/`, còn phần shell và workflow), inventory tên secret, bản nháp profile native runner, kiểm lịch sử patch kernel khi biết runner.

## 2. Phát hiện của audit nhất quán

| ID | Loại | Phát hiện | Bằng chứng |
|---|---|---|---|
| **F-01** | CONFLICT | **Thứ tự WP có ba phiên bản.** (a) Owner: dùng danh sách WP0–WP8 làm baseline, "có thể đề xuất thay đổi nếu chỉ ra dependency kỹ thuật" ([S13] dòng 46-60), rồi "Giữ nguyên WP0–WP8 do user định nghĩa" ([S132] dòng 56). (b) [CTR] dòng 513: `WP0 → {WP1, WP2, WP3} → {WP4, WP5} → WP6 → WP7 → WP8`, cách nhóm song song là của Claude (PROPOSED). (c) [WP0] §10.2: `WP0 → (WP1-Spec + WP2)`, `WP2 → (WP1-Impl + WP3 + WP5)`, PROPOSED. (b) và (c) khác nhau ở vị trí WP3 và WP1-Impl. HAR-DAG-01 vẫn mở ([REG] dòng 46). [WP0] §11 gate 12 cần DAG được phê duyệt trước khi đóng WP0 | trích dẫn trong ô |
| **F-02** | CONFLICT | **Lớp O và effect ngoại sinh (C-5).** OD-2 chấp nhận lớp O ([ODR] dòng 30-41) nhưng không nói O có áp cho effect ngoại sinh không. Quyết định đã chốt: "Broker observation không tự đóng external effect nếu thiếu provider receipt hoặc outcome mà contract cho phép broker xác minh" ([S13] dòng 40) và "không thay thế provider-signed receipt hoặc outcome có thể kiểm chứng" ([S132] dòng 54). Nếu O do broker sinh và được dùng để đóng effect ngoại sinh thì trái hai câu này. Đề xuất của reviewer (AR-05, [CTR] dòng 425) tương thích với [S13] dòng 40 nhưng vẫn là PROPOSED | [ODR] 30-41; [S13] 40; [S132] 54; [CTR] 425 |
| **F-03** | Tiêu chí đóng không hợp lệ | Tiêu chí KEY-01 trong [DES] dòng 531: mục (1) "không con hay cháu nào có `AIOS_PROVIDER_*`" dựa trên **tên**; mục (2) lint AST. Cả hai trái invariant OD-1 "không chứng minh an toàn chỉ bằng cách lọc một số tên biến" ([ODR] dòng 20). [CTR] dòng 204-211 đã sửa (T-KEY-VAL theo giá trị, AST chỉ là lint) nhưng [DES] chưa được đánh dấu STALE ở mục này | [DES] 531; [ODR] 20, 24-26; [CTR] 204-211 |
| **F-04** | Tiêu chí đóng STALE | [E2V] dòng 64 (KEY-01 tiêu chí 1, ancestor environ) thuộc PROC-01 (AR-15); [E2V] dòng 67 "full suite green" là kiểm hồi quy, không phải bằng chứng bảo mật (TC: "Do not treat CI green… as native security verification"). Nhãn "MITIGATED (env path only)" trong [E2V] có trước định nghĩa OD-4 và thiếu residual threat, evidence còn thiếu ([CTR] dòng 69-81 đã ghi STALE) | [E2V] 62-67; [CTR] 69-81 |
| **F-05** | Nguy cơ vòng phụ thuộc ẩn | RM-K1 cần RM-D2 ([CTR] dòng 529). RM-D2 cần RM-D1b **nếu** R2 assert trên `process_observation` ([CTR] dòng 525). RM-D1b cần WP1, WP5, WP6 ([CTR] dòng 527). Chọn biến thể đó sẽ kéo RM-K1 về sau WP6, trái câu "RM-K1 không cần RM-D1b" ([CTR] dòng 529, 560). Muốn giữ RM-K1 ở mức 0 thì R2 phải assert trên stdout của `run_bounded`. [DES] dòng 517 ghi điều kiện của RM-D2 là "bạn đồng ý đổi test": **đây là điều kiện owner, chưa có** | [CTR] 525-529, 560; [DES] 517 |
| **F-06** | Thiếu điều kiện tiên quyết | **RM-K1 chạm source, không chỉ test.** [DES] dòng 494 ghi phạm vi file của RM-K1 là `tests/test_subprocess_env_call_sites.py` (mở rộng AST). Invariant OD-1 đòi default-deny + allowlist theo caller/purpose/lifecycle, trong khi `core/process_env.py:22-26` @`E` là denylist. Vậy RM-K1 phải thay `child_process_environment` và mọi call site (ít nhất `adapters/bounded_process.py:408`, `core/agent_repair_worker.py:126-131`, `core/repository_patch_adapter.py:154-170`). Base để sửa (nhánh E-2 hay main) phụ thuộc **D-E2-1**, còn mở (C-4) | [DES] 494; [ODR] 20; `core/process_env.py:13-26` @`E` |
| **F-07** | CONFLICT | **Yêu cầu native cho đóng.** [CTR] dòng 588: "Mọi tiêu chí trên chạy native mới tính cho đóng blocker" (bảng gồm T-KEY-VAL của RM-K1 và T-PATH-FS của RM-C1a). Nhưng [CTR] dòng 523 (RM-C1a: "container đủ cho phần lexical") và dòng 529 (RM-K1: không ghi native). Owner hoặc reviewer độc lập (C-7) phải chọn một | [CTR] 523, 529, 588 |
| **F-08** | Giả định không có cơ sở | **RM-C1b đóng "WP2 hoặc WP4".** Nhánh WP4 là ghi vào bản copy do UID AIOS sở hữu mà UID lease không ghi được ([MX11] dòng 13). Tách UID lease là WP2, và WP4 nhận dữ liệu sau FROZEN của WP2 ([S13] dòng 54; [CTR] dòng 499-513). Hai nhánh đều cần WP2. Ghi "hoặc" làm tưởng có đường đóng không cần WP2 | [MX11] 13; [CTR] 386, 524; [S13] 52-54 |
| **F-09** | STALE / CONFLICT | **Registry v0.1 lệch OD-1.** [REG] dòng 31: B09-KEY-01 = "Provider signing keys **và verifier keyring**". OD-1 giới hạn KEY-01 ở provider signing keys; `AIOS_PROVIDER_KEYRING` chưa được phân loại (C-8, [CTR] §4A). [REG] cũng không có F7-GIT-01, B09-PROC-01, DEPLOY-SECRET-01, CI-CREDENTIAL-01. Registry chỉ là bản nháp trong chat; `git grep` ở `E` không thấy ID blocker nào. Không rõ registry nào là nguồn chính thức (UNKNOWN). Mình không sửa registry | [REG] 1-3, 31; `sources/REPO_REFS_AND_BLOBS.txt` |
| **F-10** | CONFLICT | **[WP0] v1.0 trái quyết định đã chốt** (đã nêu ở [WP0R] R-05, chưa được sửa vì không có bản WP0 mới): §8.3 coi platform là PROPOSED, trái [S13] dòng 38 / [S132] dòng 53; §6.1-6.2 cho "trusted mirror **hoặc** source representation đã kiểm chứng", yếu hơn [S13] dòng 36; §7.2 mô tả capability qua FD cho process được nhận, cần khoá lại theo [S132] dòng 52 và NR-3; §6.3 không có "copy sang inode mới" ([S13] dòng 37, [WP0R] R-03) | [WP0] §6, §7.2, §8.3; [WP0R] dòng 68, 84 |
| **F-11** | Thiếu điều kiện tiên quyết | **Zone E có ba writer** ([WP0] §2.3; [WP0R] R-02; EEA-WRITER-01 [REG] dòng 36). [S13] dòng 64-73 đòi một ledger authority duy nhất. WP1 không thể có interface chốt khi WP0 chưa giải quyết điểm này | [WP0] §2.3, §5.4; [S13] 64-73 |
| **F-12** | UNKNOWN | **Base SHA cho triển khai chưa được chọn.** `M` và `E` khác ở `core/process_env.py`; `R3` khác `M` ở `core/effect_authority.py` (L6 acceptance, EA N-1). R3 không được chạm. D-E2-1 (giữ E-2 làm giảm thiểu hay bỏ) còn mở | `sources/REPO_REFS_AND_BLOBS.txt`; [DES] dòng 561 |
| **F-13** | GAP | **Không có workstream cho bằng chứng effect ngoại sinh.** TC yêu cầu tách RM-D1a (E), RM-D1b (O) và bằng chứng effect ngoại sinh. [CTR] §10 có E, O, effect record, nhưng không RM nào sở hữu bằng chứng effect ngoại sinh. Phụ thuộc C-5 | [CTR] 402-426; [TASK] |
| **F-14** | GAP | **Thẩm quyền registry lớp E và public keyring chưa có chủ** (AR-07, PROPOSED; [CTR] dòng 423). Đóng RM-D1a cần nó ([CTR] dòng 526) nhưng chưa có ai ký, ai xoay khoá (AR-19) | [CTR] 423, 526 |
| **F-15** | CONFIRMED [src] | **RM-A1 cần WP6.** `scripts/ci_repair_apply_attempt.py:80-92` đọc khoá ký và keyring trong process apply; dòng 106-120 áp lần lượt mọi proposal trong cùng process đó. Bỏ khoá khỏi step apply chỉ được khi MB-2 (WP6) thay receipt HMAC của `repo_patch` ([CTR] dòng 399, 531) | dòng trích @`E` |
| **F-16** | CONFIRMED [src] | **Workflow đang tắt.** propose1 có `${{ false && … }}` (dòng 40-47); apply1, propose2, apply2, propose3, apply3, publish có `if: false` (dòng 150, 234, 276, 354, 396, 478). Secret có trong `env:` của step (dòng 138, 187-188, 264). Vì vậy mọi kết luận về DEPLOY-SECRET-01 và CI-CREDENTIAL-01 lúc chạy thật là NOT TESTED | `.github/workflows/ci-autonomous-repair.yml` blob `5dacd97b` |
| **F-17** | STALE → đã làm mới một phần | Inventory cũ `audits/remediation-20261219/b09-f7-prep/CALLSITE_INVENTORY.md` lập tại `R3` (32 launch, 14 Git). Bản mới (`t-site/`) ở `M` và `E`: **36** call site ngoài `tests/` (giống nhau ở hai SHA), **32** gọi trực tiếp `subprocess.*` không qua `run_bounded`, **4** qua `run_bounded`, **14** có chữ `git`; mọi lệnh gọi trực tiếp đều truyền `env=` (nhưng `env=` chỉ là bộ lọc theo tên, F-06). Chưa phủ: `scripts/minimind_isolation_e2e.sh`, bước `run:` của 15 file `.github/workflows/*.yml`, gọi động; heuristic chữ `git` sót ít nhất `scripts/test_audit_gate.py:41` (`git_files`) | `t-site/nontest_sites_63ab4b1.txt`; script sha256 `eca998d4…` |
| **F-18** | Tiêu chí không đo được | **CVE-2026-100019: "kernel phải có fix (commit upstream `da13e0e72a73`…)"** ([CTR] dòng 299). Có commit upstream không chứng minh kernel nào đã vá. OSV [web] ghi **bảy** commit sửa và khoảng vá theo nhánh: 5.15.226, 6.1.193, 6.6.163, 6.12.117, 6.18.63, 7.3.4; ánh xạ commit → nhánh không có (UNKNOWN). "Linux 7.4-rc1" ([CTR] dòng 96) chưa kiểm (UNKNOWN). Debian [web]: bookworm 6.1.194-1, trixie 6.12.117-1, sid 7.3.4-1. Kernel distro tự đánh số (Ubuntu Azure 6.8.x) không suy được từ khoảng stable; USN-9191-1 phần hiển thị không có CVE này → UNKNOWN. Kernel runner thật: UNKNOWN. Sửa: errata E-01..E-04 | [CTR] 96, 299; [web] OSV, Debian, USN-9191-1 |
| **F-19** | Thiếu điều kiện tiên quyết | **Diệt theo TID cần `PIDFD_THREAD`.** [CTR] dòng 304 viết `pidfd_open` cho mỗi TID của `cgroup.threads`. Không có `PIDFD_THREAD` (Linux 6.9), `pidfd_open` với TID không phải leader trả `EINVAL`; `PIDFD_SIGNAL_THREAD` cũng từ 6.9 [web]. Bảng kernel tối thiểu của [CTR] dòng 290-295 dừng ở 6.5 (`PIDFD_GET_INFO` 6.13 ghi "tuỳ chọn"). Nếu runner dùng kernel 6.8 thì bước dự phòng không chạy được như viết. Sửa: errata E-05..E-07 | [CTR] 290-304; [web] man7, Debian manpages, lore |
| **F-20** | Vòng phụ thuộc | **WP7 gộp có vòng.** MB-1 (verifier chỉ public key) cần public keyring có authority (MB-3, AR-07); lớp O của MB-3 cần custody khoá ở broker (MB-1). Tách thành WP7-MB3-REG → WP7-MB1 → WP7-MB3-O thì hết vòng. Sửa: errata E-08 | [CTR] 398-426, 510, 527, 531; `dag/` |
| **F-21** | Tiêu chí đóng không độc lập | **RM-C1b hai nhánh** chưa có test riêng cho từng nhánh (F-08 nêu nhánh WP4 vẫn cần FROZEN). Sửa: WO-31, errata E-09 | [CTR] 386, 524 |
| **F-22** | Tiêu chí đóng trộn hai thuộc tính | **RM-B2** gộp "thư mục Git không do candidate kiểm soát" với "Git không diễn giải bytes theo attributes/filter của candidate". P2 [ctr] cho thấy cái thứ nhất không kéo theo cái thứ hai. Sửa: WO-22 (RM-B2-DIR, RM-B2-INTERP), errata E-10 | [CTR] 530, 585-586; P2 |

## 3. Ma trận truy vết quyết định ↔ contract

Cột "Matrix v1.3" luôn là UNKNOWN (§0.3), nên chỉ ghi một lần ở đây.

| ID | Quyết định (nguồn owner) | Trạng thái | ODR v1.1 | MX11 / CTR §15A | WP0 v1.0 | CTR v1.3.3 | Ghi chú |
|---|---|---|---|---|---|---|---|
| BD-1 | Không dùng `git_safe` ([S13] 35; [S132] 49) | OWNER-APPROVED | — | — | §0.2 khớp | header khớp | |
| BD-2 | Bare mirror do `aios-git` sở hữu, candidate không có `.git` ([S13] 36; [S132] 50) | OWNER-APPROVED | NR-2 (dòng 74) | RM-B2 (MX11 19; CTR 530) | §6 yếu hơn → **CONFLICT** (F-10) | §0.2, §9, §15A | |
| BD-3 | FROZEN sau teardown; copy sang inode mới ([S13] 37; [S132] 51) | OWNER-APPROVED | — | RM-C1b, RM-B2 | §6.3 thiếu → **CONFLICT** (F-10) | §7, §9 | |
| BD-4 | Windows/macOS BLOCKED tới khi có native proof ([S13] 38; [S132] 53) | OWNER-APPROVED | NR-1 (dòng 72) | — | §8.3 coi là PROPOSED → **CONFLICT** | §0.2 NR-1 | TC nhắc lại |
| BD-5 | Tree policy nghiêm ngặt ([S13] 39) | OWNER-APPROVED | — | RM-C1a (phần lexical) | §6.3 một phần | §9, §9A | |
| BD-6 | Broker observation không tự đóng / không thay receipt hoặc outcome kiểm được ([S13] 40; [S132] 54) | OWNER-APPROVED | OD-2 không trả lời phần effect ngoại sinh | RM-D1b "không đóng được: effect ngoại sinh (C-5)" | §8.1 không nói | §10 C-5 | **CONFLICT mở** (F-02) |
| BD-7 | UNKNOWN/SUSPECT fail closed; khoá grant tới khi có reconciliation + key rotation ([S13] 41; [S132] 55) | OWNER-APPROVED | OD-2 "thiếu bằng chứng ⇒ UNKNOWN" khớp | — | §0.1 khớp | §11, §13, §14 | |
| BD-8 | Candidate không bao giờ giữ kênh provider grant ([S132] 52) | OWNER-APPROVED | NR-3 (dòng 74) | — | §7.2 cần khoá lại (F-10) | §8, §10 | |
| BD-9 | Giữ nguyên WP0–WP8 do user định nghĩa ([S132] 56; danh sách [S13] 50-58) | OWNER-APPROVED (danh sách và phạm vi WP); **cách nhóm song song: PROPOSED** | — | MX11 dòng 3 | §10.2 khác → **CONFLICT** (F-01) | §15 dòng 513 | HAR-DAG-01 |
| BD-10 | Không cấp IMPLEMENTATION_AUTHORIZED trong task v1.3 ([S13] 42) | OWNER-APPROVED cho task đó; chưa có lệnh nào khác cấp | NR-5 | — | §14 | §18 | |
| OD-1 | KEY-01 = provider signing keys; DEPLOY-SECRET-01; CI-CREDENTIAL-01; invariant default-deny ([ODR] 13-28) | OWNER-APPROVED (hướng contract) | ✓ | RM-K1 (CTR 529), hai ID mới (CTR 533-534) | không có | §4A | F-03, F-06, F-09; C-2, C-6, C-8 mở |
| OD-2 | Lớp O là sửa đổi MB-3, độc lập D-SA; E / O / effect record tách ([ODR] 30-41) | OWNER-APPROVED (hướng contract) | ✓ | RM-D1b (CTR 527) | không có | §10 dòng 402-426 | F-02, F-13; C-5 mở |
| OD-3 | RM-D1a, RM-D1b, RM-C1a, RM-C1b; P1, P2 ở mức CONTAINER-REPRODUCED ([ODR] 43-56) | OWNER-APPROVED (tên và phạm vi); **tập cạnh: PROPOSED** | ✓ | CTR 523-527 | không có | §9A, §15A, §16A | F-05, F-07, F-08 |
| OD-4 | MITIGATED = giảm một phần, chưa đạt close criteria ([ODR] 58-66) | OWNER-APPROVED | ✓ | "giảm thiểu" ở RM-B1, RM-A0, RM-C1a | không có | §18 | chưa gán cho blocker nào |
| NR-1..NR-3 | xem BD-4, BD-2, BD-8 | OWNER-APPROVED | dòng 72-74 | | | §0.2 | |
| NR-4 | Dependency graph chính xác cho RM-D1a/D1b, RM-A1, RM-B2; rà lại RM-K1 ([ODR] 75) | OWNER-APPROVED (yêu cầu); kết quả cạnh PROPOSED | dòng 75 | MX11; CTR §15A | | §15A | |
| NR-5 | Không đổi blocker status, không triển khai, không merge/deploy ([ODR] 76) | OWNER-APPROVED | dòng 76 | | | toàn bộ | |
| TC-1..TC-9 | Ràng buộc của tin nhắn task 13:32:02Z (READ-ONLY; không coi đề xuất là duyệt; CI xanh/container ≠ native; #199 frozen; Win/mac BLOCKED; tách D1a/D1b/effect ngoại sinh; tách 4 ID secret; RM-B1 chỉ là giảm thiểu) | OWNER-STATED, khớp BD/OD/NR | | | | | TC "RM-B1 không đóng F7-GIT-01" khớp NR-2 và CTR 528 |
| TC2-1..TC2-8 | Tám điểm sửa của tin nhắn 13:38:36Z: CVE theo patch thật; `PIDFD_THREAD`; tách WP7-MB1/MB3, không vòng; điều kiện đóng độc lập cho hai nhánh RM-C1b; RM-B2 tách thư mục và diễn giải; T-SITE bắt buộc cho WP0; giữ ODR và NR; giữ trạng thái D1–D7, C-1..C-8 | OWNER-STATED (yêu cầu sửa tài liệu). **T-SITE là điều kiện WP0: OWNER-APPROVED** theo lời owner ("Make T-SITE a mandatory WP0 prerequisite"). Các cách sửa cụ thể: PROPOSED | | `dag/edges.csv` | | errata E-01..E-13 | |
| D1–D7, D2a | Gói quyết định của contract | **PROPOSED** ([CTR] 2-3 header, 665-672) | không xác nhận | | D1–D6 của [WP0] §12 là họ khác (OPEN) | §17 | AR-23: trùng tên |
| D-E2-1, D-SA, D-F7PATH, D-ATTR, D-PROC, D-GITENV, D-INTEG, D-PATHFORM | Câu hỏi của [DES] §13 dòng 561-570 | **UNKNOWN** (chờ owner); D-GITCFG lựa chọn denylist bị loại (NR-2), D-SA(b) bị loại (NR-3), D-PLAT gỡ (NR-1) | §3 dòng 80-91 | | | §17 C-1, C-3, C-4 | |
| D8a/D8b split, H-04 | [WP0] §9, §12 | PROPOSED / OPEN | — | — | §9, §12 | — | ngoài phạm vi E-2; ảnh hưởng WP1, WP6 |
| Registry v0.1 | [REG] | PROPOSED (tự ghi chưa duyệt) | — | — | — | — | F-09 |

## 4. Đồ thị phụ thuộc với loại cạnh và kiểm vòng

### 4.1 Loại cạnh

| Mã | Nghĩa |
|---|---|
| `IMPL` | phải xong trước khi **bắt đầu triển khai** |
| `CLOSE` | phải có trước khi **xét đóng** |
| `DEC` | chờ **quyết định owner** |
| `ORDER` | thứ tự WP |
| `MIT` / `NOCLOSE` | chỉ giảm thiểu / khẳng định không đóng được đích (không tính khi kiểm vòng) |

Nhãn cạnh: OA = OWNER-APPROVED, P = PROPOSED, C = CONFLICT. Authorization triển khai (`AUTH`) áp cho **mọi** task triển khai nên không vẽ thành cạnh riêng.

### 4.2 Danh sách cạnh

Bản đầy đủ, máy đọc được: `dag/edges.csv` (71 cạnh, sha256 `b0f70c7a…`). Tóm tắt theo cụm:

| Cụm | Cạnh | Nhãn | Nguồn |
|---|---|---|---|
| WP0 | T-SITE, SECRET-INV, NATIVE-PROFILE `IMPL→` WP0; HAR-DAG-01, D1–D7, EEA-WRITER-01 `DEC→` WP0 | T-SITE: OA (13:38:36Z #6); còn lại P | E-11; [WP0] §11 |
| Thứ tự WP | WP0 `ORDER→` WP1, WP2, WP3; WP2, WP3 `→` WP4; WP1 `→` WP5; WP4, WP5 `→` WP6 | danh sách WP: OA; cách nhóm: P, **C** với [WP0] §10.2 | [S13] 50-60; [CTR] 513; F-01 |
| Kernel | KERNEL-PREREQ `IMPL→` WP2; `CLOSE→` RM-C1b-A | P | E-03, E-05 |
| Mức 0 | D-PATHFORM, D-ATTR, C-3 `DEC→` RM-C1a; D-E2-1, đổi test R2 `DEC→` RM-D2; C-1 `DEC→` RM-D1a; RM-D1a, RM-D2, T-SITE, SECRET-INV `IMPL→` RM-K1; C-8 `DEC→` SECRET-INV; D-GITENV `DEC→` RM-B1; D-PROC `DEC→` RM-A0 | P | [CTR] 523-532; F-05, F-06 |
| RM-C1b | WP0 `IMPL→` RM-C1b-A; WP2 `CLOSE→` RM-C1b-A; WP2 (BD-3) và WP4 `CLOSE→` RM-C1b-B | P; WP2→B: OA (BD-3) | E-09 |
| RM-B2 | WP0, WP3 `IMPL→` RM-B2-DIR; WP1, WP2 `CLOSE→` RM-B2-DIR; WP3 `IMPL→` RM-B2-INTERP; WP4 `CLOSE→` RM-B2-INTERP; D-ATTR `DEC→` RM-B2-INTERP; RM-B2-DIR, RM-B2-INTERP, WP8 `CLOSE→` F7-GIT-01 | P | E-10 |
| WP7 | WP1 `IMPL→` WP7-MB3-REG; WP7-MB3-REG, WP2, WP5, WP6, cổng "issuer + trust anchor + receipt verification sẵn sàng" `IMPL→` WP7-MB1; WP7-MB1, WP1, WP5, WP6 `IMPL→` WP7-MB3-O; C-5 `DEC→` WP7-MB3-O; WP7-MB3-O `IMPL→` RM-D1b | cổng: OA ([S13] 57); C-5: **C**; còn lại P | E-08 |
| Đóng | WP7-MB3-REG, RM-D1a, WP6 `CLOSE→` RM-D1a-close; WP7-MB1, WP1, WP2, WP5, WP6 `IMPL→` RM-A1; RM-A1, WP8 `CLOSE→` B09-PROC-01; RM-K1 `CLOSE→` B09-KEY-01; C-7, NATIVE-PROFILE `→` WP8 | P | [CTR] 526, 529, 531 |
| Không đóng (ngoài kiểm vòng) | RM-K1 `NOCLOSE→` PROC-01, D8-L6-01, DEPLOY-SECRET-01, CI-CREDENTIAL-01; RM-B1 `MIT/NOCLOSE→` F7-GIT-01; RM-A0 `MIT/NOCLOSE→` PROC-01; RM-C1a `MIT→` F7-GIT-01, PROC-01; `NOCLOSE→` TOCTOU | OA (OD-1, OD-3, NR-2, TC) | |

### 4.3 Kiểm vòng

Lệnh: `cd dag && python3 -I cycle_check.py edges.csv` (thuật toán Kahn; bỏ cạnh `MIT`, `NOCLOSE`). Script sha256 `69c4f184…`. Output (`dag/cycle_check.out`):

```
edges=71 nodes=46 topo_sorted=46
CYCLE: none
```

Đối chứng: chỉ hai cạnh của WP7 chưa tách (`WP7-MB1 → WP7-MB3` vì keyring authority, `WP7-MB3 → WP7-MB1` vì custody khoá O), cùng script cho `CYCLE among: WP7-MB1,WP7-MB3` (`dag/cycle_check_unsplit_wp7.out`). Kiểm vòng chỉ chứng minh tập cạnh PROPOSED này nhất quán; không chứng minh tập cạnh đúng.

### 4.4 Hình

```
 DEC của owner                     Mức 0 (mỗi việc cần AUTH riêng)
 D-PATHFORM, D-ATTR, C-3 ──► RM-C1a ──MIT──► F7-GIT-01, PROC-01  (NOCLOSE: TOCTOU)
 D-E2-1, đổi test R2 ──────► RM-D2 ──┐
 C-1 (D-SA) ───────────────► RM-D1a ─┼─IMPL─► RM-K1 ──CLOSE──► B09-KEY-01
 C-8 ─► SECRET-INV ──────────────────┤          NOCLOSE: PROC-01, D8-L6-01, DEPLOY-SECRET-01, CI-CREDENTIAL-01
 T-SITE (bắt buộc cho WP0) ──────────┘
 D-GITENV ─► RM-B1 (MIT)   D-PROC ─► RM-A0 (MIT)   C-2, C-6 ─► DEPLOY-SECRET-01, CI-CREDENTIAL-01 (chưa có workstream)

 T-SITE, SECRET-INV, NATIVE-PROFILE, HAR-DAG-01, D1–D7, EEA-WRITER-01 ──► WP0 DESIGN_ACCEPTED
 WP0 ─┬─► WP1 ─────────────┬─────────────────────► WP5 ─┐
      ├─► WP2 ◄─ KERNEL-PREREQ (≥6.9 / ≥6.13, CVE vá theo E-03)
      │     └─► RM-C1b-A (CLOSE)                         │
      └─► WP3 ─► RM-B2-DIR (IMPL), RM-B2-INTERP (IMPL)   │
   WP2 + WP3 ─► WP4 ─► RM-C1b-B (CLOSE, cùng WP2 theo BD-3); RM-B2-INTERP (CLOSE)
   WP4 + WP5 ─► WP6 (MB-2) ─► RM-D1a-close (cùng WP7-MB3-REG)
   WP1 ─► WP7-MB3-REG ─► WP7-MB1 (cần WP2, WP5, WP6, cổng issuer/anchor) ─► RM-A1 ─► B09-PROC-01 (cùng WP8)
                         WP7-MB1 + WP1 + WP5 + WP6 + C-5 ─► WP7-MB3-O ─► RM-D1b
   WP7-MB1, WP7-MB3-O, C-7, NATIVE-PROFILE ─► WP8 ─► xét đóng F7-GIT-01 (cùng RM-B2-DIR, RM-B2-INTERP), B09-PROC-01
```

## 5. Work breakdown WP0–WP8

Quy ước: không task nào có IMPLEMENTATION_AUTHORIZED. "Owner/role" theo [CTR] §5, §15 và [WP0] §13; người cụ thể chưa chỉ định (UNKNOWN). File dự kiến đổi là PROPOSED, đọc tại `E` (trùng `M` trừ `core/process_env.py`).

### WP0: contract (không code)

**WO-01. Đóng WP0 (DESIGN_ACCEPTED)**
- Owner/role: owner chấp nhận; GPT duy trì contract; Claude, Gemini phản biện ([WP0] §13). Authorization: không áp dụng. Sẵn sàng: BLOCKED.
- File/interface: không đổi source.
- Invariant / threat: một writer cho mỗi authority domain ([S13] 64-73); candidate không tự xác nhận ([WP0] §0.1 #5).
- Root cause / reproducer: [WP0R] R-01..R-04 (`repro/v132_forged_receipt_e2e_main_e0eabdd.out`, `v132_cgroup_kill_leader_exit.out`, [ctr]).
- Test: [WP0] §11 gate 1-15. Native: không cho WP0.
- Phụ thuộc: **WO-02 T-SITE (bắt buộc, OA)**, WO-03, WO-04, HAR-DAG-01 (F-01), D1–D7, D2a, EEA-WRITER-01 (F-11), F-10, C-1..C-8, K-1, K-2 (errata E-13).
- Close: gate 12 (DAG được duyệt), gate 15 (owner chấp nhận), T-SITE đủ phạm vi.
- Rủi ro còn lại: WP0 đóng ≠ security PASS.

**WO-02. T-SITE: inventory mọi call site subprocess và Git** — điều kiện bắt buộc của WP0
- Owner/role: reviewer (Claude); owner duyệt phạm vi. Authorization: không cần authorization triển khai. Sẵn sàng: **READ-ONLY-PREP** (bản đầu đã lập).
- File: không đổi. Đã quét AST mọi `*.py` ở `M` và `E` (đọc bằng `git show`, không import mã repo): `t-site/tsite_scan.py` (sha256 `eca998d4…`), `t-site/tsite_e0eabdd.jsonl`, `t-site/tsite_63ab4b1.jsonl`, `t-site/nontest_sites_63ab4b1.txt`.
- Kết quả (CONFIRMED [src], AST): 36 call site ngoài `tests/`, giống nhau ở `M` và `E`. 32 gọi trực tiếp (`subprocess.run` 28, `Popen` 2, `check_output` 2), 4 qua `run_bounded` (`adapters/kicad/adapter.py:165`, `adapters/minimind/runner.py:150`, `adapters/pcb_eda/adapter.py:249`, `adapters/process.py:48`). 14 có chữ `git`, gồm: `core/agent_repair_worker.py:127`; `core/repository_patch_adapter.py:154, 160, 172`; `scripts/ci_repair_apply.py:19`; `scripts/ci_repair_apply_attempt.py:21`; `scripts/ci_repair_propose.py:27, 33, 42`; `scripts/ci_repair_publish.py:17`; `scripts/ci_repair_run_trusted_tests.py:117, 120`; `scripts/run_pcb_eda_schematic_durable.py:50`; `adapters/minimind/adapter.py:51`. Mọi lệnh gọi trực tiếp đều có `env=`; 3 lệnh `run_bounded` không truyền `env` nên nhận `os.environ` đã lọc ở `adapters/bounded_process.py:408`.
- Còn thiếu để đạt T-SITE: `scripts/minimind_isolation_e2e.sh`; bước `run:` của 15 workflow trong `.github/workflows/` (Git và lệnh chạy với secret trong `env:`); import động; Git gọi qua biến (heuristic sót `scripts/test_audit_gate.py:41`). Base cuối chưa chọn (F-12).
- Invariant: mọi launch được liệt kê với đường đi env, cwd, quyền, có chạy Git hay mã candidate không, có qua `run_bounded` không.
- Test: T-SITE ([CTR] 575) chạy lại trên base đã chọn; so với grep; reviewer độc lập kiểm.
- Native: không. Phụ thuộc: owner duyệt phạm vi; F-12.
- Close: inventory có SHA, script, sha256, output, kèm phân loại CAND-GIT / UNTRUSTED / TRUSTED và phần shell, workflow.
- Rủi ro: call site động có thể sót.

**WO-03. Inventory secret theo OD-1** — READ-ONLY-PREP (liệt kê); phân loại chờ C-8
- File: không đổi; nguồn `env:` của workflow, `os.environ.get` trong mã. Không ghi giá trị.
- Root cause: P3 [ctr] (`p3_e2_name_filter.v1.3.3.out`).
- Close: inventory có version; owner duyệt phân loại. Rủi ro: secret nạp từ ngoài repo.

**WO-04. Profile native runner, kernel và reviewer độc lập** — READ-ONLY-PREP (bản nháp); duyệt chờ C-7, K-1, K-2
- Interface: image, kernel và patch level (errata E-03: bản vá đúng nhánh hoặc advisory distro; T36 native), có `PIDFD_THREAD`/`PIDFD_SIGNAL_THREAD` (≥ 6.9) và nếu chọn thì `PIDFD_GET_INFO` (≥ 6.13), systemd (`OpenFile=`), polkit, cgroup v2, Yama, UID không root.
- Root cause: AR-22; F-18, F-19.
- Close: owner duyệt profile và reviewer. Rủi ro: runner GitHub-hosted có thể dưới 6.9 (UNKNOWN).

**WO-05. Kiểm lịch sử patch kernel của runner đã chọn** — READ-ONLY-PREP khi biết runner
- Việc: với kernel cụ thể của runner, đọc advisory distro, changelog nhánh stable, tìm các commit sửa của OSV (E-01) và bản sửa hồi quy nếu có (E-04). Kết quả ghi [web]; không thay T36 native.
- Phụ thuộc: K-1 (biết runner). Close: bảng "kernel X: đã vá / chưa vá / UNKNOWN" có nguồn.

### Mức 0: giảm thiểu trước WP (mỗi việc cần authorization riêng)

**WO-10. RM-C1a: lexical/canonical path validation** — CONDITIONAL
- File: `core/agent_repair_worker.py` `_safe_path` (98-124); `core/repository_patch_adapter.py` `_safe_repo_path` (126-150), `register` (62), `apply_via_aios` (201-233: kiểm path trước `create_effect` dòng 225); module dùng chung mới (tên PROPOSED); test mới.
- Invariant: không đường ghi nào chứa thành phần `.git` (thư mục hoặc gitfile, mọi biến thể hoa thường/Unicode), `..`, đường tuyệt đối, `C:`; từ chối trước `create_effect`.
- Reproducer: `audits/e2-v2-design-20261219/v1.0/repro/c_path_matrix_v1.py` → `c_path_matrix_e2_63ab4b1.out` [ctr]. Test: T-PATH-FS ([CTR] 582).
- Native: CONFLICT (F-07). Phụ thuộc: D-PATHFORM, D-ATTR, C-3; AUTH.
- Close: phần lexical; review độc lập (C-7). Rủi ro: race (WO-31), diễn giải Git (WO-22).

**WO-11. RM-D2: tách test R2 khỏi chữ ký** — CONDITIONAL
- File: `tests/test_m6_process_adapter.py:40-49` và test "command is not shell interpolated".
- Reproducer: [E2V] dòng 20 (full suite ở `E`: 2 failed), dòng 39 (C4). Hồi quy chỉ có ở `E`.
- Test: R2 mới assert trên stdout `run_bounded`; mutation `shell=True` phải bị bắt.
- Phụ thuộc: D-E2-1; owner đồng ý đổi test ([DES] 517); chọn biến thể stdout (F-05). Close: full suite xanh trên base đã chọn (close của task, không phải của blocker).

**WO-12. RM-D1a: provider-signed receipt E** — CONDITIONAL
- File: `adapters/process.py`, `core/effect_authority.py` `_verify_provider_receipt` (1009-1022), `core/provider_ed25519.py:33`, `tests/conftest.py`, `tests/provider_keys.py`.
- Invariant: verifier chỉ giữ public key Ed25519; AIOS không ký thay provider.
- Reproducer: nhánh HMAC `effect_authority.py:1016-1022`; R-G1 [ctr]. Test: fixture Ed25519, T-SIG-*.
- Phụ thuộc: C-1. Xét đóng (RM-D1a-close) cần WP6 (bỏ HMAC) và **WP7-MB3-REG** (keyring có authority). Rủi ro: D8-L6-01 mở tới khi bỏ HMAC.

**WO-13. RM-K1: khép B09-KEY-01 (provider signing keys)** — CONDITIONAL
- File: `core/process_env.py:13-26` (default-deny + allowlist theo caller/purpose/lifecycle, OD-1); 36 call site của WO-02; test T-KEY-VAL. Khác [DES] dòng 494 (F-06).
- Invariant: không giá trị provider signing key trong env, cmdline của mọi hậu duệ.
- Reproducer: P3, `v131_provider_key_inheritance.*`, `v132_forged_receipt_e2e.*` [ctr]. Test: T-KEY-VAL ([CTR] 581).
- Native: CONFLICT (F-07). Phụ thuộc: WO-11, WO-12, WO-02, WO-03, C-8, D-E2-1.
- Close: [CTR] 204-211 mục 1-6 (PROPOSED). Rủi ro: không đóng PROC-01, D8-L6-01, DEPLOY-SECRET-01, CI-CREDENTIAL-01.

**WO-14. RM-B1: allowlist `GIT_*`** — CONDITIONAL (D-GITENV). Chỉ giảm thiểu; **không đóng F7-GIT-01** (NR-2, TC). Test: T-GIT với `GIT_CONFIG_*`; runner (proxy). Nếu dùng nhãn MITIGATED phải kèm ba trường của OD-4.

**WO-15. RM-A0 (tuỳ chọn)** — CONDITIONAL (D-PROC). Không dùng để đóng PROC-01.

**WO-16. DEPLOY-SECRET-01**, **WO-17. CI-CREDENTIAL-01** — BLOCKED: chưa có workstream; C-2, C-6. File liên quan: workflow dòng 138, 264 (`TRY_PROVIDER_TOKEN`), `GH_TOKEN` ở propose1, `permissions:`; `core/effect_authority.py:639-646`. Chạy thật NOT TESTED (F-16).

### WP1: ledger và anchor client

**WO-20** — BLOCKED (WP0). File: UNKNOWN (WP0 phải ánh xạ L3/L5/L6). Invariant: một writer, CAS có epoch ([CTR] §5, §12). Test: T-L1 (cross-UID `O_WRONLY` → EACCES), crash matrix §14. Native: T-L1. Phụ thuộc: WO-01, D1, D4. Close: H-04 ([WP0] §9.3, PROPOSED).

### WP2: containment và launcher

**WO-21** — BLOCKED (WP0, KERNEL-PREREQ, native).
- File: mới (`launcher/`, profile systemd, rule polkit).
- Invariant: FROZEN (a)-(i) ([CTR] §7) cộng E-07 (record ghi kernel, trạng thái vá, số PID/TID diệt dự phòng); không `CAP_SYS_ADMIN`.
- **Kernel/API tối thiểu (errata E-05):** `openat2` 5.6; `CLONE_INTO_CGROUP` 5.7; `close_range` 5.9; `cgroup.kill` 5.14; `SO_PEERPIDFD`/`SCM_PIDFD` 6.5; **`PIDFD_THREAD`, `PIDFD_SIGNAL_THREAD` 6.9**; `PIDFD_GET_INFO` 6.13 (bắt buộc nếu chọn K-2 = kiểm cgroup bằng pidfd). Thiếu → BLOCKED.
- **Diệt dự phòng theo TID (errata E-06):** freeze → đọc `cgroup.threads` → `pidfd_open(tid, PIDFD_THREAD)` → xác nhận task vẫn trong cgroup lease sau khi mở → `pidfd_send_signal(…, SIGKILL, NULL, PIDFD_SIGNAL_THREAD)`; lệch → TAINTED.
- CVE-2026-100019: kernel chỉ được coi là đã vá theo E-03; bước dự phòng vẫn bắt buộc.
- Test: T36 (native), T-KILL-TID-1 (TID không phải leader, leader đã thoát: bị diệt), T-KILL-TID-2 (TID bị dùng lại giữa đọc và mở: không gửi signal ra ngoài cgroup), T-KILL-TID-3 (exec ở thread phụ), T5-T32.
- Native: **bắt buộc**. Phụ thuộc: WO-01, D2, D3, WO-04, WO-05, K-1, K-2.
- Close: NATIVE_VERIFIED + review độc lập. Rủi ro: bootstrap circularity ([WP0] §10.3).

**WO-31. RM-C1b: filesystem containment và TOCTOU** — BLOCKED (WP2; nhánh B thêm WP4)

Hai nhánh, mỗi nhánh một bộ test riêng. Đạt một nhánh là đủ cho RM-C1b; cả hai đều cần native và review độc lập. Reproducer chung: P1 [ctr] (`p1_dirfd_rename_toctou.v1.3.3.out`, ghi rơi vào `.git/hooks` không cần symlink).

*Nhánh A: ghi sau WP2 FROZEN (không còn writer)*

| Test | Kịch bản | Kỳ vọng |
|---|---|---|
| T-C1B-A1 | yêu cầu apply khi chưa có `LEASE_FROZEN` hợp lệ cho đúng `lease_id`/`attempt_id` | refuse trước `create_effect`; không byte nào được ghi |
| T-C1B-A2 | process lease chạy vòng rename kiểu P1 tới khi teardown; sau FROZEN mới apply | 0 byte dưới `.git/**`; mọi lần mở dùng `openat2` với `RESOLVE_BENEATH \| RESOLVE_NO_SYMLINKS \| RESOLVE_NO_MAGICLINKS \| RESOLVE_NO_XDEV` |
| T-C1B-A3 | giữ một thread sống sau khi leader thoát (kiểu CVE-2026-100019) | không phát FROZEN; apply bị refuse; lease TAINTED |
| T-C1B-A4 | process thuộc UID khác (không phải lease, không phải AIOS) cố ghi vào cây trong lúc apply | EACCES; kiểm `st_uid`, mode của mọi thư mục cha |

Điều kiện đóng A: A1-A4 đạt native trên kernel đúng WO-04; record FROZEN có E-07; reviewer độc lập.

*Nhánh B: ghi vào bản copy niêm phong bất biến (WP4)*

| Test | Kịch bản | Kỳ vọng |
|---|---|---|
| T-C1B-B1 | sau khi seal, UID lease và UID khác `open(O_WRONLY)`, `rename`, `unlink`, `link` trong cây copy | EACCES với mọi thao tác |
| T-C1B-B2 | so inode | mọi file trong copy có `st_nlink == 1`, `st_dev` khác tmpfs lease; không chung inode với nguồn |
| T-C1B-B3 | FD mở từ trước tới nguồn (kiểu V13-1) ghi tiếp sau seal | digest copy không đổi khi đọc lại |
| T-C1B-B4 | chạy tấn công P1 bằng UID lease nhắm vào cây copy trong lúc apply | 0 byte dưới `.git/**` của copy; apply chỉ ghi vào copy, không ghi ngược về worktree candidate |
| T-C1B-B5 | copy bắt đầu khi không có `LEASE_FROZEN` | refuse (BD-3) |

Điều kiện đóng B: B1-B5 đạt native; xác nhận nhánh B **dựa** trên record FROZEN của WP2 (BD-3), không phải đường bỏ qua WP2. Không dùng `chattr +i` làm bằng chứng bất biến (V13-1).

Rủi ro còn lại (cả hai): Git diễn giải nội dung (WO-22); D-state quá timeout → không có FROZEN.

### WP3: `aios-git`, mirror, extractor

**WO-22. RM-B2: bare mirror do `aios-git` sở hữu** — BLOCKED (WP0 DESIGN_ACCEPTED)
- File: `core/agent_repair_worker.py` `_git` (126-131), `_require_base`; `core/repository_patch_adapter.py` `_require_clean_base` (151-185); `scripts/ci_repair_apply_attempt.py`; các call site Git khác của WO-02; thành phần `aios-git` mới.
- Root cause: P2 [ctr] (`p2_gitattributes_builtin.v1.3.3.out`); [E2V] C2.
- Phụ thuộc: WO-01; D-ATTR, D-INTEG, D-GITENV. Close tổng: cả RM-B2-DIR và RM-B2-INTERP đạt native, rồi WP8.

*RM-B2-DIR: cô lập thư mục Git* (cần WP0, WP3 để triển khai; WP1, WP2 để xét đóng)

| Test | Kịch bản | Kỳ vọng |
|---|---|---|
| T-B2D-1 | cây candidate có `.git` (thư mục hoặc gitfile), `.gitmodules` | refuse (BD-2, BD-5) |
| T-B2D-2 | `strace -f -e trace=openat,execve` mọi lần AIOS gọi Git | không `openat` vào worktree `.git`, hooks, config của candidate; không `execve` ngoài `/usr/bin/git` |
| T-B2D-3 | UID lease ghi vào mirror (config, hooks, `objects/info/alternates`, refs, `info/attributes`) | EACCES; mirror mode 0700 của `aios-git` |
| T-B2D-4 | vector qua config: `core.fsmonitor`, `core.hooksPath`, `core.sshCommand`, credential helper, `includeIf`, `GIT_CONFIG_*` của cha | không chương trình nào của candidate chạy; `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `HOME` do AIOS đặt |
| T-B2D-5 | `CANDIDATE_COMMIT` ghi lên ledger | chỉ chấp nhận từ role `aios-git` (WP1) |
| T-B2D-6 | lặp lại T-B2D-3, T-B2D-4 trên native với UID tách (WP2) | như trên |

*RM-B2-INTERP: cô lập cách Git diễn giải nội dung* (cần WP3 để triển khai; WP4 để xét đóng)

| Test | Kịch bản | Kỳ vọng |
|---|---|---|
| T-B2I-1 | `.gitattributes` của candidate với `text`, `eol=lf/crlf`, `ident`, `working-tree-encoding` | blob trong tree = hash của bytes gốc; P2 không tái hiện |
| T-B2I-2 | attributes gọi `filter`, `diff`, `merge` driver | không driver nào chạy; tree không đổi |
| T-B2I-3 | `export-ignore`, `export-subst` | không ảnh hưởng tree |
| T-B2I-4 | dựng tree từ bản copy niêm phong (WP4) bằng `hash-object --no-filters` + `mktree` (PROPOSED, [CTR] changelog #7) | `tree_oid == expected_tree_oid` tính từ `base_oid` cộng file trong proposal |
| T-B2I-5 | đổi bytes copy sau khi tính `manifest_digest` | L6 refuse (manifest không khớp tree) |
| T-B2I-6 | cờ index của candidate (assume-unchanged, skip-worktree), exclude, `core.worktree` (D-INTEG) | không ảnh hưởng vì không dùng index/worktree của candidate |

Rủi ro còn lại: D-ATTR (cho phép proposal ghi `.gitattributes`) chỉ vô hại khi RM-B2-INTERP đạt; mirror cùng UID với candidate chỉ chuyển lỗ ([DES] 211).

### WP4: verifier copy, tree policy trên snapshot

**WO-23** — BLOCKED (WP2 FROZEN, WP3). File: `aios-verify` mới ([CTR] §9). Invariant: BD-3, BD-5; verifier không ký (D5, PROPOSED). Test: T37, T38, T-C1B-B1..B5, T-B2I-4..5. Native: cần. Close: mở khoá nhánh B của RM-C1b và phần đóng của RM-B2-INTERP.

### WP5: broker, kênh lease, bảng action class

**WO-24** — BLOCKED (WP0, WP1). Invariant: BD-8, NR-3; broker không ký bytes do child chọn (OD-2). Test: T8, T22, T24, T32, T40, T-SIG-ORACLE. Native: cần. Phụ thuộc: D4, D6.

### WP6: predicate L6, MB-2

**WO-25** — BLOCKED (WP4, WP5). File: `core/effect_authority.py` (1016-1022), `core/repository_patch_adapter.py:222-229`, `core/repair_reconcile.py:104-110`. Invariant: predicate [CTR] §10 (D7, PROPOSED). Root cause: D8-L6-01, R-G1 [ctr]. Test: T39. Close: D8-L6-01 sau khi bỏ HMAC.

### WP7: tách ba deliverable (errata E-08)

**WO-27a. WP7-MB3-REG: registry lớp E/O và public keyring có authority** — BLOCKED (WP1)
- File: cấu hình deployment mới (ký, pin hash) cho `ED25519_KEYRING_ENV` (`core/provider_ed25519.py:30`) và bảng lớp provider ([DES] 492, `core/capabilities.py`).
- Invariant: thiếu lớp → UNKNOWN; đổi lớp E→O lúc chạy → refuse (AR-07, PROPOSED). Lifecycle khoá public (cấp, xoay, thu hồi): chưa định nghĩa (AR-19), phải chốt ở đây.
- Test: registry giả, hash lệch, lớp thiếu → refuse/UNKNOWN. Native: không cho logic. Close: review độc lập. Mở khoá RM-D1a-close và WP7-MB1.

**WO-27b. WP7-MB1: khoá chỉ ở broker; #121, `PROVIDER_GRANT`** — BLOCKED
- Chỉ bắt đầu khi issuer, trust anchor, receipt verification sẵn sàng ([S13] 57, OA).
- File: `core/provider_authority.py`; workflow `env:` dòng 187-188 và các job apply; `scripts/ci_repair_apply_attempt.py:80-92`; `core/repository_patch_adapter.py:223`.
- Invariant: không process nào ngoài broker giữ khoá ký provider; verifier chỉ public key (từ WO-27a); candidate không giữ kênh grant (BD-8).
- Test: T31; T-KEY-VAL mở rộng cho mọi process không phải broker; R-G5.
- Native/infra: cần [infra] cho #121, anchor; native cho UID tách.
- Phụ thuộc: WO-27a, WO-21 (WP2), WO-24 (WP5), WO-25 (WP6). Close: review độc lập.

**WO-27c / WO-26. WP7-MB3-O: lớp O (RM-D1b)** — BLOCKED
- File: `core/runtime.py` (`execute_attempt`), broker, record ledger ([DES] 492).
- Invariant: OD-2 (gắn attempt, repository, process identity, lifecycle; thiếu ⇒ UNKNOWN); 5 ràng buộc chống oracle (AR-06, PROPOSED); khoá O tách miền với khoá receipt, giữ theo custody của WO-27b.
- Test: T-SIG-ORACLE. Native: process identity.
- Phụ thuộc: WO-27b, WP1, WP5, WP6; **C-5** (CONFLICT với BD-6). Close: native, WP8.

**WO-28. RM-A1: tách UID + broker** — BLOCKED. Phụ thuộc: WP1, WP2, WP5, WP6, **WO-27b** (không cần WO-27c). File: `scripts/ci_repair_apply_attempt.py:80-120`, `core/repository_patch_adapter.py:223`, workflow. Test: T-CONF-01..08, R-G5. Native: bắt buộc. Close: B09-PROC-01 sau WP8.

### WP8 và ngoài WP

**WO-29. Review đối kháng độc lập** — BLOCKED (C-7, native, mọi WP). Exact SHA, native runner, không stub module bảo mật ([S13] 58).

**WO-30. Bằng chứng effect ngoại sinh** — BLOCKED (GAP, F-13; C-5). Không tự tạo ID.

## 6. Việc tiến hành được mà không cần authorization triển khai

Đây là toàn bộ danh sách. Tất cả chỉ đọc, không đổi repo, registry hay trạng thái blocker; vẫn chạy khi owner yêu cầu.

| Task | Đã làm trong bản này | Còn lại |
|---|---|---|
| WO-02 T-SITE | quét AST ở `M`, `E` (`t-site/`) | shell script, bước `run:` của 15 workflow, gọi động, phân loại CAND-GIT/UNTRUSTED/TRUSTED, base cuối |
| WO-03 inventory secret | — | liệt kê tên từ workflow và mã; phân loại chờ C-8 |
| WO-04 profile native (bản nháp) | yêu cầu kernel/API ghi ở WO-21, errata E-05 | duyệt chờ C-7, K-1, K-2 |
| WO-05 lịch sử patch kernel | khoảng vá stable và Debian [web] (errata E-02) | kernel của runner cụ thể, khi K-1 có câu trả lời |
| Bảo trì tài liệu | errata v1.3.3, DAG, kiểm vòng | cập nhật khi owner quyết định |

Không task triển khai nào (WO-10 trở đi) thuộc danh sách này.

## 7. Bảng sẵn sàng

| Task | WP | Sẵn sàng | Authorization | Còn chờ |
|---|---|---|---|---|
| WO-01 đóng WP0 | WP0 | BLOCKED | không áp dụng | WO-02 (bắt buộc), WO-03, WO-04, F-01, F-10, F-11, D1–D7, D2a, C-1..C-8, K-1, K-2 |
| WO-02 T-SITE | WP0 | **READ-ONLY-PREP** | không cần | phần shell, workflow, phân loại |
| WO-03 inventory secret | WP0 | **READ-ONLY-PREP** | không cần | C-8 cho phân loại |
| WO-04 profile native | WP0 | **READ-ONLY-PREP** (bản nháp) | không cần | C-7, K-1, K-2 để duyệt |
| WO-05 lịch sử patch kernel | WP0/WP2 | **READ-ONLY-PREP** | không cần | K-1 |
| WO-10 RM-C1a | mức 0 | CONDITIONAL | NOT AUTHORIZED | D-PATHFORM, D-ATTR, C-3; F-07 |
| WO-11 RM-D2 | mức 0 | CONDITIONAL | NOT AUTHORIZED | D-E2-1; đồng ý đổi test; biến thể stdout |
| WO-12 RM-D1a | mức 0 | CONDITIONAL | NOT AUTHORIZED | C-1 (đóng: WP6, WO-27a) |
| WO-13 RM-K1 | mức 0 | CONDITIONAL | NOT AUTHORIZED | WO-11, WO-12, WO-02, WO-03, C-8, D-E2-1, F-07 |
| WO-14 RM-B1 | mức 0 | CONDITIONAL | NOT AUTHORIZED | D-GITENV |
| WO-15 RM-A0 | mức 0 | CONDITIONAL | NOT AUTHORIZED | D-PROC |
| WO-16, WO-17 | — | BLOCKED | NOT AUTHORIZED | chưa có workstream; C-2, C-6 |
| WO-20 ledger | WP1 | BLOCKED | NOT AUTHORIZED | WO-01; D1, D4 |
| WO-21 containment | WP2 | BLOCKED | NOT AUTHORIZED | WO-01; KERNEL-PREREQ; native |
| WO-31 RM-C1b | WP2/WP4 | BLOCKED | NOT AUTHORIZED | A: WP2; B: WP2 (BD-3) + WP4; native |
| WO-22 RM-B2 | WP3 | BLOCKED | NOT AUTHORIZED | WO-01; D-ATTR, D-INTEG, D-GITENV; đóng: WP1, WP2, WP4, native, WP8 |
| WO-23 verifier | WP4 | BLOCKED | NOT AUTHORIZED | WO-21, WO-22; native |
| WO-24 broker | WP5 | BLOCKED | NOT AUTHORIZED | WO-01, WO-20; native |
| WO-25 L6, MB-2 | WP6 | BLOCKED | NOT AUTHORIZED | WO-20, WO-23, WO-24 |
| WO-27a WP7-MB3-REG | WP7 | BLOCKED | NOT AUTHORIZED | WO-20 |
| WO-27b WP7-MB1 | WP7 | BLOCKED | NOT AUTHORIZED | WO-27a, WO-21, WO-24, WO-25; cổng issuer/anchor |
| WO-27c WP7-MB3-O (RM-D1b) | WP7 | BLOCKED | NOT AUTHORIZED | WO-27b, WP1, WP5, WP6; C-5 |
| WO-28 RM-A1 | WP2+WP5+WP7 | BLOCKED | NOT AUTHORIZED | WP1, WP2, WP5, WP6, WO-27b; native |
| WO-29 review độc lập | WP8 | BLOCKED | NOT AUTHORIZED | C-7, native, mọi WP |
| WO-30 effect ngoại sinh | — | BLOCKED | NOT AUTHORIZED | C-5; chưa có workstream |

**Không được bắt đầu khi chưa có owner approval:** mọi task WO-10 trở đi; duyệt WO-01 và WO-04; thêm DEPLOY-SECRET-01, CI-CREDENTIAL-01 vào registry (C-6); gán nhãn MITIGATED cho bất kỳ blocker nào (NR-5).

**Không được bắt đầu phần đóng khi chưa có năng lực native runner:** WO-21, WO-31 (cả hai nhánh), WO-23, WO-24, WO-27b, WO-27c, WO-28, WO-29; phần đóng của WO-22 (cả RM-B2-DIR và RM-B2-INTERP); phần đóng của WO-10, WO-13 nếu owner chọn native ở F-07. Phiên này không có native runner, nên không kết quả nào ở đây là native.

## 8. Quyết định owner còn phải chốt

1. **Authorization triển khai:** hiện không có cho task nào. Nếu cấp, cấp theo từng task, kèm base SHA.
2. **Base SHA và vai trò E-2 (D-E2-1):** main `e0eabdd` hay nhánh E-2 `63ab4b1` (F-06, F-12).
3. **Thứ tự WP (HAR-DAG-01):** [CTR] §15 hay [WP0] §10.2 (F-01). Tách WP7 thành MB3-REG → MB1 → MB3-O (E-08) cũng chờ duyệt.
4. **D1–D7, D2a và một writer cho Zone E** (vẫn PROPOSED; F-11).
5. **C-1:** D-SA (a) hay (c).
6. **RM-D2:** đồng ý đổi test R2 và assert trên stdout `run_bounded` (F-05).
7. **Native cho đóng KEY-01 và RM-C1a** (F-07).
8. **C-5:** lớp O với effect ngoại sinh, so với quyết định "broker observation không tự đóng external effect"; có tạo workstream bằng chứng effect ngoại sinh không (F-02, F-13).
9. **C-2, C-6:** mức P, close criteria, khi nào và ai thêm DEPLOY-SECRET-01, CI-CREDENTIAL-01 vào registry.
10. **C-8:** phân loại `AIOS_PROVIDER_KEYRING`, `AIOS_AUTHORITY_ATTESTATION_SECRET`, `AIOS_EVIDENCE_SIGNING_SECRET`, `DEEPSEEK_API_KEY`.
11. **C-3, C-4 còn lại:** F7-PATH-01; D-ATTR, D-PROC, D-GITENV, D-INTEG, D-PATHFORM.
12. **C-7:** reviewer độc lập.
13. **K-1 (mới):** runner native nào và kernel nào, khi kernel GitHub-hosted có thể dưới 6.9 và chưa rõ đã vá CVE-2026-100019.
14. **K-2 (mới):** kiểm TID còn trong cgroup bằng `PIDFD_GET_INFO` (cần ≥ 6.13) hay bằng `/proc`.
15. **Registry chính thức** và dòng B09-KEY-01 theo OD-1 (F-09).

## 9. Kết luận

**Hiện không có task triển khai nào được authorize để bắt đầu. Số task được phép: 0.** Căn cứ: [ODR] dòng 4 và 76 (NR-5); [S13] dòng 42; [WP0] §14; [CTR] dòng 683; hai tin nhắn owner 13:32:02Z và 13:38:36Z đều yêu cầu READ-ONLY.

Việc làm được ngay mà không cần authorization triển khai (READ-ONLY-PREP), nếu owner yêu cầu: **WO-02** (hoàn tất T-SITE: shell, workflow, phân loại), **WO-03** (liệt kê tên secret), **WO-04** (bản nháp profile native), **WO-05** (lịch sử patch của kernel runner, khi biết runner).

Khi owner bắt đầu cấp quyền, ứng viên sớm nhất (vẫn chờ quyết định ở §8): **WO-10 RM-C1a** (D-PATHFORM, D-ATTR, C-3), **WO-11 RM-D2** (D-E2-1, đồng ý đổi test), **WO-12 RM-D1a** (C-1); WO-13 RM-K1 đi sau ba việc này và WO-02, WO-03. Mọi việc từ WP1 trở đi chờ WP0 DESIGN_ACCEPTED, mà WP0 giờ bắt buộc có T-SITE; phần đóng của chúng chờ native runner.

Không kết quả container nào ở đây là native verification. Không blocker nào đổi trạng thái. Nên nhờ ChatGPT đối chiếu độc lập bản này và errata với ODR v1.1, contract v1.3.3 và WP0 v1.0.
