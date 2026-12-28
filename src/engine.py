from __future__ import annotations

import abc
import contextlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from src.config import ExecutionLimits
from src.models import ExecutionResult, ExecutionStatus


class BaseEngine(abc.ABC):
    """Abstract execution engine interface."""

    @property
    def engine_name(self) -> str:
        """Returns the engine identifier ('native', 'fallback', or 'mock')."""
        return "base"

    @property
    def precision_disclosure(self) -> str:
        """Returns telemetry precision characteristics of this engine."""
        return "unspecified"

    @property
    def disclosure_label(self) -> str:
        """Returns a formatted disclosure string, e.g. 'native (kernel rusage)'."""
        return f"{self.engine_name} ({self.precision_disclosure})"

    @abc.abstractmethod
    def execute(
        self,
        source_path: Path,
        limits: ExecutionLimits,
        input_data: str = "",
        args: list[str] | None = None,
    ) -> ExecutionResult:
        """Executes a target binary strictly within configured hardware limits."""


class MockEngine(BaseEngine):
    """Deterministic in-memory mock engine for testing and validation harnesses."""

    @property
    def engine_name(self) -> str:
        return "mock"

    @property
    def precision_disclosure(self) -> str:
        return "simulated"

    def execute(
        self,
        source_path: Path,
        limits: ExecutionLimits,
        input_data: str = "",
        args: list[str] | None = None,
    ) -> ExecutionResult:
        status = ExecutionStatus.OK

        try:
            with open(source_path, "r", encoding="utf-8", errors="replace") as f:
                first_line = f.readline().strip()
                if first_line.startswith("# STATUS: "):
                    raw_status = first_line.split("# STATUS: ")[1].strip()
                    try:
                        status = ExecutionStatus(raw_status)
                    except ValueError:
                        pass
        except FileNotFoundError:
            status = ExecutionStatus.INTERNAL_ERROR

        return ExecutionResult(
            status=status,
            stdout="Simulated output." if status == ExecutionStatus.OK else "",
            stderr="Simulated error." if status != ExecutionStatus.OK else "",
            exit_code=0 if status == ExecutionStatus.OK else 1,
            cpu_time_ms=15.5,
            peak_memory_bytes=1024 * 1024,
        )


class NativeEngine(BaseEngine):
    """Native POSIX execution engine using the Rust PyO3 FFI bridge."""

    @property
    def engine_name(self) -> str:
        return "native"

    @property
    def precision_disclosure(self) -> str:
        return "kernel rusage"

    @classmethod
    def is_available(cls) -> bool:
        if sys.platform == "win32":
            return False
        try:
            import aestra_core  # noqa: F401

            return True
        except ImportError:
            return False

    def execute(
        self,
        source_path: Path,
        limits: ExecutionLimits,
        input_data: str = "",
        args: list[str] | None = None,
    ) -> ExecutionResult:
        if not self.is_available():
            return ExecutionResult(
                status=ExecutionStatus.INTERNAL_ERROR,
                stderr="Native engine is only available on supported POSIX platforms with compiled aestra_core.",
                exit_code=1,
                error_message="Native extension 'aestra_core' is not available",
            )

        try:
            import aestra_core

            cmd_args: list[str] = args if args is not None else []
            telemetry = aestra_core.execute_native(
                str(source_path),
                cmd_args,
                input_data,
                limits.time_limit_ms,
                limits.memory_limit_mb,
                limits.output_limit_bytes,
            )

            status_str = telemetry.get("status", "INTERNAL_ERROR")
            try:
                status = ExecutionStatus(status_str)
            except ValueError:
                status = ExecutionStatus.INTERNAL_ERROR

            stdout_str = str(telemetry.get("stdout", ""))
            stderr_str = str(telemetry.get("stderr", ""))
            err_msg = telemetry.get("error_message")

            stdout_str, stderr_str, status, err_msg = _enforce_output_limits(
                stdout_str, stderr_str, limits.output_limit_bytes, status, err_msg
            )

            return ExecutionResult(
                status=status,
                exit_code=int(telemetry.get("exit_code", 0)),
                cpu_time_ms=float(telemetry.get("cpu_time_ms", 0.0)),
                peak_memory_bytes=int(telemetry.get("peak_memory_bytes", 0)),
                stdout=stdout_str,
                stderr=stderr_str,
                error_message=err_msg,
            )
        except Exception as e:  # noqa: BLE001
            return ExecutionResult(
                status=ExecutionStatus.INTERNAL_ERROR,
                stderr=str(e),
                exit_code=1,
                error_message=f"Native execution crash: {e}",
            )


def _enforce_output_limits(
    stdout_str: str,
    stderr_str: str,
    limit_bytes: int,
    status: ExecutionStatus,
    err_msg: str | None = None,
) -> tuple[str, str, ExecutionStatus, str | None]:
    if limit_bytes <= 0:
        return stdout_str, stderr_str, status, err_msg

    stdout_b = stdout_str.encode("utf-8", errors="replace")
    if len(stdout_b) > limit_bytes:
        status = ExecutionStatus.OUTPUT_LIMIT_EXCEEDED
        err_msg = f"Output limit exceeded ({limit_bytes} bytes)"
        stdout_str = (
            stdout_b[:limit_bytes].decode("utf-8", errors="ignore")
            + "\n[TRUNCATED - OUTPUT LIMIT EXCEEDED]"
        )

    stderr_b = stderr_str.encode("utf-8", errors="replace")
    if len(stderr_b) > limit_bytes:
        stderr_str = (
            stderr_b[:limit_bytes].decode("utf-8", errors="ignore")
            + "\n[TRUNCATED - OUTPUT LIMIT EXCEEDED]"
        )

    return stdout_str, stderr_str, status, err_msg


def _measure_windows_peak_memory(proc_handle: int) -> int:
    """Measures peak working set size of a Windows process handle in bytes."""
    if sys.platform != "win32":
        return 0
    with contextlib.suppress(Exception):
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = ProcessMemoryCounters()
        pmc.cb = ctypes.sizeof(ProcessMemoryCounters)
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            kernel32 = getattr(windll, "kernel32", None)
            func = (
                getattr(kernel32, "K32GetProcessMemoryInfo", None) if kernel32 else None
            )
            if func is None and hasattr(windll, "psapi"):
                func = getattr(windll.psapi, "GetProcessMemoryInfo", None)
            if func is not None and bool(func(proc_handle, ctypes.byref(pmc), pmc.cb)):
                return int(pmc.PeakWorkingSetSize)
    return 0


def _measure_posix_peak_memory() -> int:
    """Measures peak memory of child processes on POSIX systems in bytes."""
    if sys.platform == "win32":
        return 0
    with contextlib.suppress(Exception):
        import resource

        getrusage: Any = getattr(resource, "getrusage", None)
        rusage_children = getattr(resource, "RUSAGE_CHILDREN", None)
        if callable(getrusage) and rusage_children is not None:
            usage = getrusage(rusage_children)
            if sys.platform == "darwin":
                return int(usage.ru_maxrss)
            return int(usage.ru_maxrss * 1024)
    return 0


_SENSITIVE_ENV_PATTERNS: frozenset[str] = frozenset(
    {
        "KEY",
        "TOKEN",
        "SECRET",
        "AUTH",
        "PASS",
        "CREDENTIAL",
        "PRIVATE",
    }
)

_SAFE_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "LD_LIBRARY_PATH",
        "DYLD_LIBRARY_PATH",
    }
)


def get_sanitized_environment(
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Builds a sanitized environment for subprocess execution, stripping secrets."""
    source = os.environ if base_env is None else base_env
    sanitized: dict[str, str] = {}
    for k, v in source.items():
        k_upper = k.upper()
        if any(pat in k_upper for pat in _SENSITIVE_ENV_PATTERNS):
            continue
        if k_upper in _SAFE_ENV_ALLOWLIST or not any(
            s in k_upper for s in ("SECRET", "TOKEN", "KEY", "AUTH", "PASS")
        ):
            sanitized[k] = v
    return sanitized


def _kill_process_tree(proc: subprocess.Popen[Any] | None) -> None:
    """Terminates a process and its descendants to prevent process leaks."""
    if proc is None:
        return
    with contextlib.suppress(Exception):
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        else:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    with contextlib.suppress(Exception):
        proc.kill()


def _measure_windows_cpu_time_ms(proc_handle: int) -> float | None:
    """Measures user + kernel CPU time of a Windows process handle in milliseconds."""
    if sys.platform != "win32":
        return None
    with contextlib.suppress(Exception):
        import ctypes
        from ctypes import wintypes

        ft_creation = wintypes.FILETIME()
        ft_exit = wintypes.FILETIME()
        ft_kernel = wintypes.FILETIME()
        ft_user = wintypes.FILETIME()

        windll = getattr(ctypes, "windll", None)
        kernel32 = getattr(windll, "kernel32", None) if windll else None
        func = getattr(kernel32, "GetProcessTimes", None) if kernel32 else None
        if func is not None and bool(
            func(
                proc_handle,
                ctypes.byref(ft_creation),
                ctypes.byref(ft_exit),
                ctypes.byref(ft_kernel),
                ctypes.byref(ft_user),
            )
        ):
            kernel_100ns = (ft_kernel.dwHighDateTime << 32) | ft_kernel.dwLowDateTime
            user_100ns = (ft_user.dwHighDateTime << 32) | ft_user.dwLowDateTime
            return (kernel_100ns + user_100ns) / 10_000.0
    return None


def _communicate_bounded(
    proc: subprocess.Popen[str],
    input_data: str,
    timeout_sec: float,
    output_limit_bytes: int,
) -> tuple[str, str, bool, bool]:
    """Feeds stdin and reads stdout/stderr with bounded memory, killing on flood or timeout."""
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    exceeded = threading.Event()
    max_capture = output_limit_bytes + 1 if output_limit_bytes > 0 else 0

    def _read_stream(stream: Any, target: list[str]) -> None:
        if stream is None:
            return
        captured = 0
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                if max_capture > 0:
                    remaining = max_capture - captured
                    if remaining > 0:
                        target.append(chunk[:remaining])
                        captured += len(chunk[:remaining])
                    if captured >= max_capture and not exceeded.is_set():
                        exceeded.set()
                        _kill_process_tree(proc)
                        break
                else:
                    target.append(chunk)
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError, ValueError):
                stream.close()

    def _write_stdin() -> None:
        if proc.stdin is None:
            return
        try:
            if input_data:
                proc.stdin.write(input_data)
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(BrokenPipeError, OSError, ValueError):
                proc.stdin.close()

    t_in = threading.Thread(target=_write_stdin, daemon=True)
    t_out = threading.Thread(
        target=_read_stream, args=(proc.stdout, stdout_chunks), daemon=True
    )
    t_err = threading.Thread(
        target=_read_stream, args=(proc.stderr, stderr_chunks), daemon=True
    )
    t_in.start()
    t_out.start()
    t_err.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc)
        with contextlib.suppress(Exception):
            proc.wait(timeout=2.0)

    t_in.join(timeout=1.0)
    t_out.join(timeout=1.0)
    t_err.join(timeout=1.0)

    return "".join(stdout_chunks), "".join(stderr_chunks), exceeded.is_set(), timed_out


class SubprocessEngine(BaseEngine):
    """Cross-platform fallback execution engine using process isolation and kernel telemetry."""

    @property
    def engine_name(self) -> str:
        return "fallback"

    @property
    def precision_disclosure(self) -> str:
        return "wall-clock timing, approximate"

    def execute(
        self,
        source_path: Path,
        limits: ExecutionLimits,
        input_data: str = "",
        args: list[str] | None = None,
    ) -> ExecutionResult:
        extra_args: list[str] = args if args is not None else []
        if source_path.suffix == ".py":
            cmd = [sys.executable, str(source_path)] + extra_args
        else:
            cmd = [str(source_path)] + extra_args
        timeout_sec = limits.time_limit_ms / 1000.0

        start_time = time.perf_counter()
        proc: subprocess.Popen[str] | None = None
        try:
            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "env": get_sanitized_environment(),
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True

            proc = subprocess.Popen(cmd, **popen_kwargs)
            proc_handle_raw = getattr(proc, "_handle", None)
            proc_handle: int | None = (
                int(proc_handle_raw) if proc_handle_raw is not None else None
            )

            stdout_str, stderr_str, output_flooded, timed_out = _communicate_bounded(
                proc, input_data, timeout_sec, limits.output_limit_bytes
            )
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0

            if timed_out:
                return ExecutionResult(
                    status=ExecutionStatus.TIME_LIMIT_EXCEEDED,
                    stdout=stdout_str,
                    stderr=stderr_str,
                    exit_code=-1,
                    cpu_time_ms=elapsed_ms,
                    peak_memory_bytes=0,
                    error_message=f"Time limit exceeded ({limits.time_limit_ms}ms)",
                )

            peak_mem = 0
            if sys.platform == "win32" and proc_handle is not None:
                peak_mem = _measure_windows_peak_memory(proc_handle)
                win_cpu = _measure_windows_cpu_time_ms(proc_handle)
                if win_cpu is not None and win_cpu > 0.0:
                    elapsed_ms = win_cpu
            else:
                peak_mem = _measure_posix_peak_memory()

            status = (
                ExecutionStatus.OUTPUT_LIMIT_EXCEEDED
                if output_flooded
                else (
                    ExecutionStatus.OK
                    if proc.returncode == 0
                    else ExecutionStatus.RUNTIME_ERROR
                )
            )
            if (
                not output_flooded
                and limits.memory_limit_bytes > 0
                and peak_mem > limits.memory_limit_bytes
            ):
                status = ExecutionStatus.MEMORY_LIMIT_EXCEEDED

            err_msg: str | None = (
                f"Output limit exceeded ({limits.output_limit_bytes} bytes)"
                if output_flooded
                else None
            )
            stdout_str, stderr_str, status, err_msg = _enforce_output_limits(
                stdout_str, stderr_str, limits.output_limit_bytes, status, err_msg
            )

            return ExecutionResult(
                status=status,
                stdout=stdout_str,
                stderr=stderr_str,
                exit_code=proc.returncode if proc.returncode is not None else 0,
                cpu_time_ms=elapsed_ms,
                peak_memory_bytes=peak_mem,
                error_message=err_msg,
            )
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                out, err = proc.communicate() if proc is not None else ("", "")
            except Exception:  # noqa: BLE001
                out, err = "", ""
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            return ExecutionResult(
                status=ExecutionStatus.TIME_LIMIT_EXCEEDED,
                stdout=out or "",
                stderr=err or "",
                exit_code=-1,
                cpu_time_ms=elapsed_ms,
                peak_memory_bytes=0,
                error_message=f"Time limit exceeded ({limits.time_limit_ms}ms)",
            )
        except Exception as e:  # noqa: BLE001
            _kill_process_tree(proc)
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            return ExecutionResult(
                status=ExecutionStatus.INTERNAL_ERROR,
                stdout="",
                stderr=str(e),
                exit_code=-1,
                cpu_time_ms=elapsed_ms,
                peak_memory_bytes=0,
                error_message=str(e),
            )


def get_engine() -> BaseEngine:
    """Returns the optimal execution engine available on the current host system."""
    if NativeEngine.is_available():
        return NativeEngine()
    return SubprocessEngine()
