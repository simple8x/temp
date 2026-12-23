from __future__ import annotations

import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

_POSIX = os.name == "posix"


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False
    network_isolated: bool = False


def _read_capped(fh: IO[bytes], limit: int) -> tuple[str, bool]:
    fh.flush()
    fh.seek(0)
    data = fh.read(limit + 1)
    truncated = len(data) > limit
    return data[:limit].decode("utf-8", errors="replace"), truncated


def _kill_group(proc: subprocess.Popen[Any]) -> None:
    """Giết cả process group (cháu chắt fork ra), không chỉ tiến trình con trực tiếp."""
    if _POSIX:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


class SubprocessSandbox:
    """Sandbox cục bộ cho chế độ Code-in-Sandbox (chỉ dùng cho dev/test tin cậy vừa).

    - Chạy trong thư mục tạm độc lập, `python -I`, env tối thiểu (không rò secret của cha).
    - Session/process group riêng: hết timeout thì SIGKILL toàn bộ nhóm, kể cả tiến trình cháu
      (v1.0 chỉ kill con trực tiếp và có thể treo vì cháu giữ pipe stdout).
    - stdout/stderr ghi ra file tạm, chỉ đọc tối đa max_output_bytes (không nạp hết vào RAM).
    - POSIX rlimit: CPU, kích thước file ghi ra (FSIZE), bộ nhớ ảo (AS).

    KHÔNG phải ranh giới bảo mật cho mã thù địch: không cô lập filesystem. Dùng
    DockerSandbox cho mã không tin cậy. Tiến trình gọi setsid() có thể thoát khỏi nhóm.

    v1.1.0: nếu hệ thống có `unshare` (util-linux) và `network_none=True` (mặc định),
    tiến trình con chạy trong network namespace riêng (không mạng). Nếu không có
    quyền (container không có CAP_SYS_ADMIN) thì chạy thẳng như trước và đặt
    `SandboxResult.network_isolated=False` để caller biết rõ mức bảo vệ thực tế.
    """

    def __init__(
        self,
        timeout_sec: float = 5.0,
        max_output_bytes: int = 32_768,
        *,
        max_file_bytes: int = 16 * 1024 * 1024,
        memory_limit_mb: int | None = 512,
        network_none: bool = True,
    ) -> None:
        if timeout_sec <= 0 or max_output_bytes <= 0:
            raise ValueError("timeout_sec and max_output_bytes must be > 0")
        self.timeout_sec = timeout_sec
        self.max_output_bytes = max_output_bytes
        self.max_file_bytes = max_file_bytes
        self.memory_limit_mb = memory_limit_mb
        self.network_none = network_none

    def _unshare_cmd(self) -> list[str] | None:
        if not self.network_none or not _POSIX:
            return None
        unshare = shutil.which("unshare")
        return [unshare, "--net", "--fork"] if unshare else None

    def _preexec(self) -> None:  # chạy trong tiến trình con (POSIX)
        import resource

        cpu = int(math.ceil(self.timeout_sec)) + 1
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (self.max_file_bytes, self.max_file_bytes))
        if self.memory_limit_mb:
            mem = self.memory_limit_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    def run_python(self, code: str) -> SandboxResult:
        with tempfile.TemporaryDirectory(prefix="hgao_sbx_") as tmpdir, \
                tempfile.TemporaryFile() as out_fh, tempfile.TemporaryFile() as err_fh:
            script = Path(tmpdir) / "task.py"
            script.write_text(code, encoding="utf-8")
            clean_env = {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": tmpdir,
                "TMPDIR": tmpdir,
                "LANG": "C.UTF-8",
            }
            popen_kw: dict[str, Any] = {}
            if _POSIX:
                popen_kw = {"start_new_session": True, "preexec_fn": self._preexec}
            cmd = [sys.executable, "-I", str(script)]
            net_iso = False
            if _POSIX and self._unshare_cmd() is not None:
                try:
                    probe = subprocess.run(
                        [*self._unshare_cmd(), "true"], capture_output=True, timeout=5, check=False
                    )
                    if probe.returncode == 0:
                        cmd = [*self._unshare_cmd(), *cmd]
                        net_iso = True
                except (OSError, subprocess.TimeoutExpired):
                    pass
            proc = subprocess.Popen(
                cmd,
                cwd=tmpdir,
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=out_fh,
                stderr=err_fh,
                **popen_kw,
            )
            timed_out = False
            try:
                proc.wait(timeout=self.timeout_sec)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                _kill_group(proc)  # dọn cả tiến trình cháu còn sót kể cả khi con đã thoát
                proc.wait()
            stdout, t1 = _read_capped(out_fh, self.max_output_bytes)
            stderr, t2 = _read_capped(err_fh, self.max_output_bytes)
            return SandboxResult(
                exit_code=124 if timed_out else proc.returncode,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                truncated=t1 or t2,
                network_isolated=net_iso,
            )


class DockerSandbox:
    """Sandbox production: --network=none, rootfs read-only, cap-drop ALL, no-new-privileges,
    user nobody, giới hạn RAM/CPU/PID; hết timeout thì `docker kill` container (v1.0 chỉ
    giết CLI client nên container vẫn chạy tiếp)."""

    def __init__(
        self,
        image: str = "python:3.11-slim",
        timeout_sec: float = 10.0,
        *,
        memory: str = "256m",
        cpus: str = "0.5",
        pids_limit: int = 64,
        max_output_bytes: int = 32_768,
        docker_bin: str = "docker",
    ) -> None:
        if not image or image.startswith("-") or any(c.isspace() for c in image):
            raise ValueError(f"Invalid docker image reference: {image!r}")
        self.image = image
        self.timeout_sec = timeout_sec
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.max_output_bytes = max_output_bytes
        self.docker_bin = docker_bin

    def build_command(self, name: str) -> list[str]:
        return [
            self.docker_bin, "run", "--rm", "-i",
            "--name", name,
            "--network=none",
            "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            f"--memory={self.memory}",
            f"--memory-swap={self.memory}",
            f"--cpus={self.cpus}",
            f"--pids-limit={self.pids_limit}",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--env", "PYTHONDONTWRITEBYTECODE=1",
            self.image,
            "python3", "-I", "-",
        ]

    def _force_remove(self, name: str) -> None:
        for args in (["kill", name], ["rm", "-f", name]):
            try:
                subprocess.run([self.docker_bin, *args], capture_output=True, timeout=15, check=False)
            except (subprocess.TimeoutExpired, OSError):
                pass

    def run_python(self, code: str) -> SandboxResult:
        name = f"hgao-sbx-{uuid.uuid4().hex[:16]}"
        with tempfile.TemporaryFile() as out_fh, tempfile.TemporaryFile() as err_fh:
            popen_kw: dict[str, Any] = {"start_new_session": True} if _POSIX else {}
            proc = subprocess.Popen(
                self.build_command(name),
                stdin=subprocess.PIPE,
                stdout=out_fh,
                stderr=err_fh,
                **popen_kw,
            )
            timed_out = False
            try:
                proc.communicate(input=code.encode("utf-8"), timeout=self.timeout_sec)
            except subprocess.TimeoutExpired:
                timed_out = True
                self._force_remove(name)
                _kill_group(proc)
                proc.wait()
            stdout, t1 = _read_capped(out_fh, self.max_output_bytes)
            stderr, t2 = _read_capped(err_fh, self.max_output_bytes)
            if timed_out:
                stderr = (stderr + "\nDocker sandbox timeout").lstrip()
            return SandboxResult(
                exit_code=124 if timed_out else proc.returncode,
                stdout=stdout,
                stderr=stderr,
                timed_out=timed_out,
                truncated=t1 or t2,
            )
