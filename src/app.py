from __future__ import annotations

import argparse
import contextlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from src.checker import BaseChecker, CheckerMode, FloatToleranceChecker, OutputChecker
from src.compiler import CompilationError, CompilerManager
from src.config import Config
from src.engine import get_engine
from src.path_diagnostics import collect_path_diagnosis
from src.runner import TestCase
from src.sdk import Fuzzer, Judge, Minimizer

REPO_ROOT = Path(__file__).resolve().parent.parent

STARTER_TEMPLATES: dict[str, dict[str, str]] = {
    "py": {
        "label": "Python",
        "filename": "solution.py",
        "code": (
            "import sys\n\n"
            "def solve() -> None:\n"
            "    data = sys.stdin.read().split()\n"
            "    if not data:\n"
            "        return\n"
            "    print(sum(int(x) for x in data))\n\n"
            'if __name__ == "__main__":\n'
            "    solve()\n"
        ),
    },
    "cpp": {
        "label": "C++17",
        "filename": "solution.cpp",
        "code": (
            "#include <iostream>\n"
            "using namespace std;\n\n"
            "int main() {\n"
            "    ios::sync_with_stdio(false);\n"
            "    cin.tie(nullptr);\n"
            "    long long x, sum = 0;\n"
            "    while (cin >> x) sum += x;\n"
            "    cout << sum << '\\n';\n"
            "    return 0;\n"
            "}\n"
        ),
    },
    "c": {
        "label": "C11",
        "filename": "solution.c",
        "code": (
            "#include <stdio.h>\n\n"
            "int main(void) {\n"
            "    long long x, sum = 0;\n"
            '    while (scanf("%lld", &x) == 1) sum += x;\n'
            '    printf("%lld\\n", sum);\n'
            "    return 0;\n"
            "}\n"
        ),
    },
    "rs": {
        "label": "Rust",
        "filename": "solution.rs",
        "code": (
            "use std::io::{self, Read};\n\n"
            "fn main() {\n"
            "    let mut buf = String::new();\n"
            "    io::stdin().read_to_string(&mut buf).unwrap();\n"
            "    let sum: i64 = buf\n"
            "        .split_whitespace()\n"
            "        .filter_map(|s| s.parse::<i64>().ok())\n"
            "        .sum();\n"
            '    println!("{}", sum);\n'
            "}\n"
        ),
    },
    "go": {
        "label": "Go",
        "filename": "solution.go",
        "code": (
            "package main\n\n"
            'import (\n\t"fmt"\n\t"io"\n\t"os"\n\t"strconv"\n\t"strings"\n)\n\n'
            "func main() {\n"
            "    b, _ := io.ReadAll(os.Stdin)\n"
            "    var sum int64\n"
            "    for _, f := range strings.Fields(string(b)) {\n"
            "        v, err := strconv.ParseInt(f, 10, 64)\n"
            "        if err == nil {\n"
            "            sum += v\n"
            "        }\n"
            "    }\n"
            "    fmt.Println(sum)\n"
            "}\n"
        ),
    },
}

DEFAULT_TESTCASES: list[dict[str, str]] = [
    {"name": "01_sample", "stdin": "10 20 30\n", "expected": "60\n"},
    {"name": "02_negative", "stdin": "-5 12 -7\n", "expected": "0\n"},
]


def _get_version() -> str:
    pyproject = REPO_ROOT / "pyproject.toml"
    if pyproject.is_file():
        with contextlib.suppress(OSError):
            text = pyproject.read_text(encoding="utf-8")
            match = re.search(
                r'^\[project\]\s*(?:.*\n)*?version\s*=\s*"([^"]+)"',
                text,
                flags=re.MULTILINE,
            )
            if match:
                return match.group(1).strip()
    return "1.2.0"


def parse_local_changelog(
    repo_root: Path = REPO_ROOT, max_releases: int = 5
) -> list[dict[str, Any]]:
    """Parses local CHANGELOG.md into structured release sections (100% offline)."""
    changelog_path = repo_root / "CHANGELOG.md"
    if not changelog_path.is_file():
        return []
    try:
        lines = changelog_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    releases: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    current_section = "Notes"

    for raw in lines:
        line = raw.strip()
        if line.startswith("## ["):
            if current is not None:
                releases.append(current)
                if len(releases) >= max_releases:
                    break
            header = line[3:].strip()
            version_part = header
            date_part = ""
            if " - " in header:
                version_part, date_part = header.split(" - ", 1)
            current = {
                "version": version_part.strip("[] "),
                "date": date_part.strip(),
                "items": [],
            }
            current_section = "Notes"
        elif line.startswith("### ") and current is not None:
            current_section = line[4:].strip()
        elif line.startswith("- ") and current is not None:
            current["items"].append(
                {"section": current_section, "text": line[2:].strip()}
            )

    if current is not None and len(releases) < max_releases:
        releases.append(current)
    return releases


def _app_state_path() -> Path:
    return Path.home() / ".aestra" / "app_state.json"


def _load_app_state() -> dict[str, Any]:
    path = _app_state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_app_state(state: dict[str, Any]) -> None:
    path = _app_state_path()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def get_system_snapshot() -> dict[str, Any]:
    """Collects offline environment, compiler, PATH, and update metadata."""
    version = _get_version()
    engine = get_engine()
    compilers = CompilerManager.detect_compilers()
    path_diag = collect_path_diagnosis()
    cache_dir = Path(".aestra") / "build"
    cached_count = (
        len([p for p in cache_dir.iterdir() if p.is_file()])
        if cache_dir.is_dir()
        else 0
    )
    state = _load_app_state()
    last_version = str(state.get("last_version", ""))
    show_welcome = (not bool(state.get("first_run_seen", False))) or (
        last_version != version
    )

    return {
        "version": version,
        "platform": sys.platform,
        "engine": {
            "name": engine.engine_name,
            "precision": engine.precision_disclosure,
        },
        "compilers": compilers,
        "path_diagnosis": {
            "healthy": path_diag.status == "PASS",
            "status": path_diag.status,
            "summary": (
                f"Active executable: {path_diag.active_executable}"
                if path_diag.active_executable
                else "Resolved via module invocation"
            ),
            "issues": [
                {
                    "code": issue.code,
                    "severity": issue.severity,
                    "title": issue.summary,
                    "cause": issue.why,
                    "recovery": issue.recovery,
                }
                for issue in path_diag.issues
            ],
        },
        "cache_count": cached_count,
        "show_welcome": show_welcome,
        "is_upgrade": bool(last_version and last_version != version),
        "previous_version": last_version,
        "changelog": parse_local_changelog(),
        "templates": STARTER_TEMPLATES,
        "default_testcases": DEFAULT_TESTCASES,
    }


def _build_checker(mode: str, epsilon: float) -> BaseChecker:
    if mode == "float":
        return FloatToleranceChecker(epsilon=epsilon)
    mode_map = {
        "token": CheckerMode.TOKEN,
        "exact": CheckerMode.EXACT,
        "ignore_whitespace": CheckerMode.IGNORE_WHITESPACE,
    }
    return OutputChecker(mode=mode_map.get(mode, CheckerMode.TOKEN))


def _resolve_source_and_compile(
    work_dir: Path,
    lang: str,
    code: str,
    filename: str | None = None,
) -> tuple[Path, Path]:
    """Writes source code to temp workspace and compiles if required."""
    ext = lang if lang in STARTER_TEMPLATES else "py"
    safe_name = Path(filename).name if filename else STARTER_TEMPLATES[ext]["filename"]
    if not safe_name.endswith(f".{ext}"):
        safe_name = f"solution.{ext}"

    if not code.strip():
        raise ValueError(f"Source file '{safe_name}' is empty. Add your code first.")

    src_path = work_dir / safe_name
    src_path.write_text(code, encoding="utf-8")
    comp_res = CompilerManager.prepare(src_path)
    return src_path, comp_res.executable_path


def _execute_run_payload(payload: dict[str, Any]) -> dict[str, Any]:
    lang = str(payload.get("lang", "py"))
    code = str(payload.get("code", ""))
    stdin_data = str(payload.get("stdin", ""))
    time_limit_ms = max(50, min(int(payload.get("time_limit_ms", 2000)), 30000))
    memory_limit_mb = max(16, min(int(payload.get("memory_limit_mb", 512)), 4096))

    with tempfile.TemporaryDirectory(prefix="aestra_app_") as tmp:
        work_dir = Path(tmp)
        _, binary_path = _resolve_source_and_compile(
            work_dir, lang, code, payload.get("filename")
        )
        cfg = Config(time_limit_ms=time_limit_ms, memory_limit_mb=memory_limit_mb)
        engine = get_engine()
        res = Judge(config=cfg, engine=engine).run_single(
            binary_path, input_data=stdin_data
        )
        return {
            "ok": True,
            "status": res.status.value,
            "is_success": res.is_success,
            "exit_code": res.exit_code,
            "cpu_time_ms": round(res.cpu_time_ms, 2),
            "peak_memory_mb": round(res.peak_memory_mb, 2),
            "stdout": res.stdout,
            "stderr": res.stderr,
            "error_message": res.error_message,
            "engine": engine.engine_name,
        }


def _execute_test_payload(payload: dict[str, Any]) -> dict[str, Any]:
    lang = str(payload.get("lang", "py"))
    code = str(payload.get("code", ""))
    raw_cases = payload.get("cases", [])
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("Add at least one test case before running tests.")

    time_limit_ms = max(50, min(int(payload.get("time_limit_ms", 2000)), 30000))
    memory_limit_mb = max(16, min(int(payload.get("memory_limit_mb", 512)), 4096))
    workers = max(1, min(int(payload.get("workers", 2)), 16))
    mode = str(payload.get("mode", "token"))
    epsilon = float(payload.get("epsilon", 1e-6))

    test_cases = [
        TestCase(
            name=str(item.get("name") or f"case_{idx + 1:02d}"),
            input_data=str(item.get("stdin", "")),
            expected_output=str(item.get("expected", "")),
        )
        for idx, item in enumerate(raw_cases)
    ]

    with tempfile.TemporaryDirectory(prefix="aestra_app_") as tmp:
        work_dir = Path(tmp)
        _, binary_path = _resolve_source_and_compile(
            work_dir, lang, code, payload.get("filename")
        )
        cfg = Config(time_limit_ms=time_limit_ms, memory_limit_mb=memory_limit_mb)
        engine = get_engine()
        checker = _build_checker(mode, epsilon)
        batch = Judge(config=cfg, engine=engine, checker=checker).run(
            binary_path, test_cases=test_cases, workers=workers
        )
        return {
            "ok": True,
            "overall_verdict": batch.overall_verdict,
            "passed": batch.passed,
            "total": batch.total,
            "total_time_ms": round(batch.total_cpu_time_ms, 2),
            "max_memory_mb": round(batch.max_peak_memory_mb, 2),
            "engine": engine.engine_name,
            "results": [
                {
                    "case_name": r.case_name,
                    "verdict": r.verdict,
                    "cpu_time_ms": round(r.cpu_time_ms, 2),
                    "peak_memory_mb": round(r.peak_memory_mb, 2),
                    "diff_message": r.diff,
                }
                for r in batch.results
            ],
        }


def _execute_fuzz_payload(payload: dict[str, Any]) -> dict[str, Any]:
    lang = str(payload.get("lang", "py"))
    code = str(payload.get("code", ""))
    oracle_code = str(payload.get("oracle_code", "")).strip()
    oracle_lang = str(payload.get("oracle_lang", "py"))
    iterations = max(1, min(int(payload.get("iterations", 50)), 1000))
    workers = max(1, min(int(payload.get("workers", 2)), 16))
    minimize = bool(payload.get("minimize", True))
    time_limit_ms = max(50, min(int(payload.get("time_limit_ms", 1000)), 15000))
    memory_limit_mb = max(16, min(int(payload.get("memory_limit_mb", 512)), 4096))
    mode = str(payload.get("mode", "token"))
    epsilon = float(payload.get("epsilon", 1e-6))

    with tempfile.TemporaryDirectory(prefix="aestra_fuzz_") as tmp:
        work_dir = Path(tmp)
        _, target_bin = _resolve_source_and_compile(
            work_dir, lang, code, payload.get("filename")
        )
        oracle_bin: Path | None = None
        if oracle_code:
            oracle_dir = work_dir / "oracle"
            oracle_dir.mkdir(parents=True, exist_ok=True)
            _, oracle_bin = _resolve_source_and_compile(
                oracle_dir, oracle_lang, oracle_code, f"oracle.{oracle_lang}"
            )

        cfg = Config(time_limit_ms=time_limit_ms, memory_limit_mb=memory_limit_mb)
        engine = get_engine()
        checker = _build_checker(mode, epsilon)
        fuzzer = Fuzzer(
            target_binary=target_bin,
            oracle=oracle_bin,
            config=cfg,
            engine=engine,
            checker=checker,
        )
        report = fuzzer.run(iterations=iterations, workers=workers)

        minimized_input: str | None = None
        if report.found_bug and report.failing_input and minimize:
            minimizer = Minimizer(
                target_binary=target_bin,
                oracle=oracle_bin,
                config=cfg,
                engine=engine,
                checker=checker,
            )
            minimized_input = minimizer.minimize(report.failing_input)

        return {
            "ok": True,
            "found_bug": report.found_bug,
            "iterations_run": report.iterations_run,
            "failing_iteration": report.iterations_run if report.found_bug else None,
            "failing_input": report.failing_input,
            "minimized_input": minimized_input,
            "error_message": report.error_message,
            "target_status": (
                report.execution_result.status.value
                if report.execution_result
                else None
            ),
            "engine": engine.engine_name,
        }


def create_windows_shortcuts() -> tuple[bool, str]:
    """Creates Desktop and Start Menu shortcuts for Aestra with its icon."""
    if sys.platform != "win32":
        return False, "Desktop shortcuts are currently supported on Windows only."

    bat_path = REPO_ROOT / "aestra.bat"
    icon_path = REPO_ROOT / "assets" / "aestra.ico"
    if not bat_path.is_file():
        return False, f"Launcher not found at {bat_path}"

    desktop_lnk = Path.home() / "Desktop" / "Aestra.lnk"
    start_menu_dir = (
        Path(os.environ.get("APPDATA", str(Path.home())))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Aestra"
    )
    start_menu_lnk = start_menu_dir / "Aestra.lnk"
    start_menu_dir.mkdir(parents=True, exist_ok=True)

    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"foreach ($dest in @('{desktop_lnk!s}', '{start_menu_lnk!s}')) {{ "
        "$sc = $ws.CreateShortcut($dest); "
        f"$sc.TargetPath = '{bat_path!s}'; "
        "$sc.Arguments = 'app --detached'; "
        f"$sc.WorkingDirectory = '{REPO_ROOT!s}'; "
        "$sc.Description = 'Aestra Desktop Studio'; "
        + (f"$sc.IconLocation = '{icon_path!s}'; " if icon_path.is_file() else "")
        + "$sc.Save() }"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return False, res.stderr.strip() or "Failed to create shortcuts."
        return True, f"Shortcuts created at Desktop ({desktop_lnk}) and Start Menu."
    except OSError as exc:
        return False, str(exc)


def _find_app_browser() -> tuple[str, list[str]] | None:
    """Finds a Chromium-based browser supporting --app mode without external downloads."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        candidates.extend(
            [
                Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
                Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            ]
        )
    else:
        for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))

    for exe in candidates:
        if exe.is_file():
            return str(exe), ["--app={url}", "--window-size=1360,860"]
    return None


def _render_app_html(token: str) -> str:
    """Returns the 100% offline glassmorphic Aestra Studio HTML page."""
    safe_token = html.escape(token, quote=True)
    return _APP_HTML_TEMPLATE.replace("__AESTRA_TOKEN__", safe_token)


def _make_handler(
    session_token: str,
    shutdown_event: threading.Event,
) -> type[BaseHTTPRequestHandler]:
    class AestraAppHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            return self.headers.get("X-Aestra-Token", "") == session_token

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                body = _render_app_html(session_token).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/status":
                if not self._authorized():
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"ok": False, "error": "Invalid session token"},
                    )
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, **get_system_snapshot()})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Invalid session token"},
                )
                return

            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 2 * 1024 * 1024:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": "Payload too large"},
                )
                return

            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise TypeError("JSON object expected")
            except (ValueError, TypeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
                )
                return

            try:
                if self.path == "/api/run":
                    self._send_json(HTTPStatus.OK, _execute_run_payload(payload))
                elif self.path == "/api/test":
                    self._send_json(HTTPStatus.OK, _execute_test_payload(payload))
                elif self.path == "/api/fuzz":
                    self._send_json(HTTPStatus.OK, _execute_fuzz_payload(payload))
                elif self.path == "/api/cache/clean":
                    removed = CompilerManager().clean_cache()
                    self._send_json(HTTPStatus.OK, {"ok": True, "removed": removed})
                elif self.path == "/api/welcome/dismiss":
                    state = _load_app_state()
                    state["first_run_seen"] = True
                    state["last_version"] = _get_version()
                    _save_app_state(state)
                    self._send_json(HTTPStatus.OK, {"ok": True})
                elif self.path == "/api/shortcut":
                    ok, msg = create_windows_shortcuts()
                    self._send_json(HTTPStatus.OK, {"ok": ok, "message": msg})
                elif self.path == "/api/shutdown":
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    threading.Thread(target=shutdown_event.set, daemon=True).start()
                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": "Unknown API endpoint"},
                    )
            except (CompilationError, ValueError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
                )
            except Exception as exc:  # noqa: BLE001
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"ok": False, "error": f"Execution failed: {exc}"},
                )

    return AestraAppHandler


def start_app_server(
    port: int = 0,
) -> tuple[ThreadingHTTPServer, str, threading.Event]:
    """Starts the loopback-only Aestra desktop server and returns (server, token, shutdown_event)."""
    token = secrets.token_urlsafe(32)
    shutdown_event = threading.Event()
    handler_cls = _make_handler(token, shutdown_event)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_cls)
    server.daemon_threads = True
    return server, token, shutdown_event


def _spawn_detached_app() -> int:
    """Re-launches `aestra app` detached with no console window on Windows."""
    python_exe = Path(sys.executable)
    pythonw = python_exe.with_name("pythonw.exe")
    exe = str(pythonw if pythonw.is_file() else python_exe)
    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    subprocess.Popen(
        [exe, "-m", "src.cli", "app"],
        cwd=str(REPO_ROOT),
        creationflags=creationflags,
        close_fds=True,
    )
    return 0


def app_command(args: argparse.Namespace) -> int:
    """CLI handler for `aestra app` / `aestra gui`."""
    if getattr(args, "create_shortcut", False):
        ok, msg = create_windows_shortcuts()
        print(msg)
        return 0 if ok else 1

    if getattr(args, "detached", False) and sys.platform == "win32":
        return _spawn_detached_app()

    port = int(getattr(args, "port", 0) or 0)
    server, _token, shutdown_event = start_app_server(port=port)
    actual_port = int(server.server_address[1])
    url = f"http://127.0.0.1:{actual_port}/"

    serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serve_thread.start()

    if not getattr(args, "no_browser", False):
        browser = _find_app_browser()
        if browser is not None:
            exe, flags = browser
            cmd = [exe] + [f.format(url=url) for f in flags]
            with contextlib.suppress(OSError):
                subprocess.Popen(cmd)
        else:
            webbrowser.open(url)
        print(f"Aestra Studio running at {url} (Press Ctrl+C to stop)")
    else:
        print(f"Aestra Studio server listening on {url}")

    try:
        while not shutdown_event.is_set():
            shutdown_event.wait(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


_APP_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="aestra-token" content="__AESTRA_TOKEN__" />
<title>Aestra Studio</title>
<style>
  :root {
    --bg: #05070b;
    --glass: rgba(15, 20, 30, 0.72);
    --glass-strong: rgba(12, 16, 25, 0.9);
    --border: rgba(255, 255, 255, 0.08);
    --border-bright: rgba(99, 179, 237, 0.35);
    --text: #eef2f8;
    --muted: #8b97ab;
    --accent: #38bdf8;
    --accent-2: #818cf8;
    --ok: #22c55e;
    --warn: #f59e0b;
    --err: #ef4444;
    --mono: "Cascadia Code", "Fira Code", Consolas, "Courier New", monospace;
    --sans: "Segoe UI", Inter, -apple-system, BlinkMacSystemFont, sans-serif;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background:
      radial-gradient(900px 500px at 10% -10%, rgba(56, 189, 248, 0.14), transparent 60%),
      radial-gradient(700px 450px at 95% 0%, rgba(129, 140, 248, 0.12), transparent 55%),
      var(--bg);
    color: var(--text);
    font-family: var(--sans);
    overflow: hidden;
  }
  .shell {
    display: grid;
    grid-template-rows: 58px 1fr;
    height: 100vh;
    padding: 10px 14px 14px;
    gap: 10px;
  }
  .glass {
    background: var(--glass);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 1px solid var(--border);
    border-radius: 14px;
    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.45);
  }
  .topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 16px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 700;
    letter-spacing: 0.2px;
  }
  .badge {
    font-size: 11px;
    padding: 3px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.04);
    color: var(--muted);
  }
  .badge.ok { color: #86efac; border-color: rgba(34, 197, 94, 0.35); background: rgba(34, 197, 94, 0.12); }
  .badge.warn { color: #fde68a; border-color: rgba(245, 158, 11, 0.35); background: rgba(245, 158, 11, 0.12); }
  .badge.err { color: #fca5a5; border-color: rgba(239, 68, 68, 0.35); background: rgba(239, 68, 68, 0.12); }
  .top-actions { display: flex; align-items: center; gap: 8px; }
  button {
    font-family: var(--sans);
    cursor: pointer;
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.05);
    color: var(--text);
    border-radius: 9px;
    padding: 7px 12px;
    font-size: 12.5px;
    font-weight: 600;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: all 0.15s ease;
  }
  button:hover { background: rgba(255, 255, 255, 0.1); border-color: rgba(255,255,255,0.2); }
  button.primary {
    background: linear-gradient(135deg, rgba(56, 189, 248, 0.28), rgba(129, 140, 248, 0.28));
    border-color: var(--border-bright);
  }
  button.primary:hover { filter: brightness(1.15); }
  button.success {
    background: rgba(34, 197, 94, 0.18);
    border-color: rgba(34, 197, 94, 0.4);
    color: #bbf7d0;
  }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .workspace {
    display: grid;
    grid-template-columns: 1.25fr 1fr;
    gap: 12px;
    min-height: 0;
  }
  .pane {
    display: flex;
    flex-direction: column;
    min-height: 0;
    overflow: hidden;
  }
  .pane-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    gap: 8px;
    flex-wrap: wrap;
  }
  .controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  select, input[type="number"], input[type="text"] {
    background: rgba(7, 10, 16, 0.85);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 9px;
    font-size: 12.5px;
    outline: none;
  }
  select:focus, input:focus, textarea:focus { border-color: var(--accent); }
  .editor-wrap {
    flex: 1;
    display: grid;
    grid-template-columns: 44px 1fr;
    min-height: 0;
    background: rgba(4, 6, 10, 0.72);
  }
  .gutter {
    padding: 12px 6px;
    text-align: right;
    font-family: var(--mono);
    font-size: 13px;
    line-height: 1.55;
    color: #4b5568;
    border-right: 1px solid var(--border);
    user-select: none;
    overflow: hidden;
  }
  textarea.code {
    width: 100%;
    height: 100%;
    resize: none;
    border: none;
    outline: none;
    background: transparent;
    color: #e6edf7;
    font-family: var(--mono);
    font-size: 13px;
    line-height: 1.55;
    padding: 12px;
    tab-size: 4;
  }
  .right-col {
    display: grid;
    grid-template-rows: 1fr 1fr;
    gap: 12px;
    min-height: 0;
  }
  .tabs { display: flex; gap: 6px; }
  .tab {
    padding: 5px 10px;
    border-radius: 8px;
    font-size: 12px;
    color: var(--muted);
    background: transparent;
    border: 1px solid transparent;
  }
  .tab.active {
    color: var(--text);
    background: rgba(56, 189, 248, 0.14);
    border-color: var(--border-bright);
  }
  .scroll-body {
    flex: 1;
    overflow-y: auto;
    padding: 12px 14px;
    min-height: 0;
  }
  .case-card {
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.025);
    border-radius: 10px;
    padding: 10px;
    margin-bottom: 10px;
  }
  .case-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    margin-top: 8px;
  }
  .case-box {
    width: 100%;
    min-height: 64px;
    resize: vertical;
    background: rgba(4, 6, 10, 0.8);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px;
    font-family: var(--mono);
    font-size: 12px;
  }
  .verdict-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 9px 12px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.025);
    margin-bottom: 8px;
    font-size: 12.5px;
  }
  pre.out {
    margin: 6px 0 0;
    padding: 10px;
    border-radius: 8px;
    background: rgba(4, 6, 10, 0.85);
    border: 1px solid var(--border);
    font-family: var(--mono);
    font-size: 12px;
    white-space: pre-wrap;
    word-break: break-word;
    color: #dbeafe;
  }
  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(2, 4, 8, 0.72);
    backdrop-filter: blur(8px);
    display: none;
    align-items: center;
    justify-content: center;
    z-index: 50;
    padding: 20px;
  }
  .modal-backdrop.open { display: flex; }
  .modal {
    width: min(760px, 95vw);
    max-height: 85vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .compiler-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 8px;
    margin: 10px 0 14px;
  }
  .comp-pill {
    padding: 9px 11px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.03);
    font-size: 12px;
  }
  .label-sm { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.5px; }
</style>
</head>
<body>
<div class="shell">
  <header class="glass topbar">
    <div class="brand">
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <defs>
          <linearGradient id="ag" x1="0" y1="0" x2="24" y2="24">
            <stop offset="0%" stop-color="#38bdf8"/>
            <stop offset="100%" stop-color="#818cf8"/>
          </linearGradient>
        </defs>
        <rect x="2" y="2" width="20" height="20" rx="6" stroke="url(#ag)" stroke-width="1.8" fill="rgba(56,189,248,0.1)"/>
        <path d="M12 6.5L16.8 17.5H14.5L13.5 15H10.5L9.5 17.5H7.2L12 6.5ZM11.2 13H12.8L12 10.6L11.2 13Z" fill="url(#ag)"/>
      </svg>
      <span>Aestra Studio</span>
      <span id="versionBadge" class="badge">v1.2.0</span>
      <span id="engineBadge" class="badge">Engine: ...</span>
      <span id="healthBadge" class="badge">Checking...</span>
    </div>
    <div class="top-actions">
      <button id="btnSystem" title="System, Compilers & Updates">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/></svg>
        System &amp; Updates
      </button>
      <button id="btnShortcut" title="Create Desktop & Start Menu Shortcut (Pinnable to Taskbar)">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></svg>
        Pin / Shortcut
      </button>
      <button id="btnExit" title="Close Aestra Studio">Exit</button>
    </div>
  </header>

  <main class="workspace">
    <section class="glass pane">
      <div class="pane-head">
        <div class="controls">
          <select id="langSelect" aria-label="Language">
            <option value="py">Python</option>
            <option value="cpp">C++17</option>
            <option value="c">C11</option>
            <option value="rs">Rust</option>
            <option value="go">Go</option>
          </select>
          <input id="timeLimit" type="number" value="2000" min="50" max="30000" style="width:84px" title="Time Limit (ms)" />
          <span class="label-sm">ms</span>
          <input id="memLimit" type="number" value="512" min="16" max="4096" style="width:80px" title="Memory Limit (MB)" />
          <span class="label-sm">MB</span>
          <select id="checkerMode" title="Output Checker Mode">
            <option value="token">token</option>
            <option value="exact">exact</option>
            <option value="ignore_whitespace">ignore_ws</option>
            <option value="float">float (1e-6)</option>
          </select>
        </div>
        <div class="controls">
          <button id="btnRunSingle" class="primary">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>
            Run Stdin
          </button>
          <button id="btnRunTests" class="success">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="20 6 9 17 4 12"/></svg>
            Test All
          </button>
        </div>
      </div>
      <div class="editor-wrap">
        <div id="gutter" class="gutter">1</div>
        <textarea id="codeEditor" class="code" spellcheck="false"></textarea>
      </div>
    </section>

    <div class="right-col">
      <section class="glass pane">
        <div class="pane-head">
          <div class="tabs">
            <button class="tab active" data-tab="cases">Testcases</button>
            <button class="tab" data-tab="stdin">Custom Stdin</button>
            <button class="tab" data-tab="fuzz">Fuzz &amp; Minimize</button>
          </div>
          <button id="btnAddCase">+ Add Case</button>
        </div>
        <div class="scroll-body">
          <div id="tab-cases"></div>
          <div id="tab-stdin" style="display:none">
            <div class="label-sm" style="margin-bottom:6px">Stdin passed to "Run Stdin"</div>
            <textarea id="singleStdin" class="case-box" style="min-height:160px">10 20 30</textarea>
          </div>
          <div id="tab-fuzz" style="display:none">
            <div class="controls" style="margin-bottom:10px">
              <span class="label-sm">Iterations</span>
              <input id="fuzzIter" type="number" value="50" min="1" max="1000" style="width:76px" />
              <span class="label-sm">Workers</span>
              <input id="fuzzWorkers" type="number" value="2" min="1" max="16" style="width:66px" />
              <label style="font-size:12px;display:flex;align-items:center;gap:4px">
                <input id="fuzzMin" type="checkbox" checked /> Auto-Minimize
              </label>
              <button id="btnRunFuzz" class="primary">Start Fuzz</button>
            </div>
            <div class="label-sm" style="margin-bottom:6px">Optional Reference Oracle (Python) — leave blank for crash/limit fuzzing</div>
            <textarea id="oracleCode" class="case-box" style="min-height:120px" placeholder="import sys&#10;print(sum(int(x) for x in sys.stdin.read().split()))"></textarea>
          </div>
        </div>
      </section>

      <section class="glass pane">
        <div class="pane-head">
          <span style="font-weight:600;font-size:13px">Telemetry &amp; Verdicts</span>
          <span id="summaryPill" class="badge">Ready (Offline)</span>
        </div>
        <div id="resultsBody" class="scroll-body">
          <div style="color:var(--muted);font-size:13px">
            Click <b>Test All</b> (or press <b>Ctrl+Enter</b>) to evaluate your solution locally under sandbox limits.
          </div>
        </div>
      </section>
    </div>
  </main>
</div>

<div id="systemModal" class="modal-backdrop">
  <div class="glass glass-strong modal">
    <div class="pane-head">
      <div style="display:flex;align-items:center;gap:8px">
        <strong id="modalTitle">System Health, Compilers &amp; What's New</strong>
        <span id="welcomeTag" class="badge ok" style="display:none">Installed &amp; Ready</span>
      </div>
      <button id="btnCloseModal">Continue to Studio</button>
    </div>
    <div id="modalBody" class="scroll-body"></div>
  </div>
</div>

<script>
const TOKEN = document.querySelector('meta[name="aestra-token"]').content;
let templates = {};
let cases = [];
let snapshot = null;

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: { "X-Aestra-Token": TOKEN } };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok || !data.ok) {
    throw new Error(data.error || "Request failed");
  }
  return data;
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;" }[c]));
}

function updateGutter() {
  const lines = document.getElementById("codeEditor").value.split("\n").length;
  document.getElementById("gutter").innerHTML = Array.from({length: lines}, (_, i) => i + 1).join("<br/>");
}

function renderCases() {
  const root = document.getElementById("tab-cases");
  root.innerHTML = "";
  cases.forEach((c, idx) => {
    const div = document.createElement("div");
    div.className = "case-card";
    div.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center">
        <input type="text" value="${esc(c.name)}" data-idx="${idx}" data-field="name" style="width:160px;font-weight:600" />
        <button data-del="${idx}" style="padding:4px 8px;font-size:11px">Remove</button>
      </div>
      <div class="case-grid">
        <div>
          <div class="label-sm">Input (stdin)</div>
          <textarea class="case-box" data-idx="${idx}" data-field="stdin">${esc(c.stdin)}</textarea>
        </div>
        <div>
          <div class="label-sm">Expected Output</div>
          <textarea class="case-box" data-idx="${idx}" data-field="expected">${esc(c.expected)}</textarea>
        </div>
      </div>`;
    root.appendChild(div);
  });
  root.querySelectorAll("[data-field]").forEach(el => {
    el.addEventListener("input", e => {
      const t = e.target;
      cases[Number(t.dataset.idx)][t.dataset.field] = t.value;
    });
  });
  root.querySelectorAll("[data-del]").forEach(btn => {
    btn.addEventListener("click", e => {
      cases.splice(Number(e.currentTarget.dataset.del), 1);
      renderCases();
    });
  });
}

function renderSystemModal(data, isWelcome = false) {
  const body = document.getElementById("modalBody");
  const tag = document.getElementById("welcomeTag");
  tag.style.display = isWelcome ? "inline-flex" : "none";
  tag.textContent = data.is_upgrade ? `Updated to v${data.version}` : `Installed v${data.version}`;

  const pathHtml = data.path_diagnosis.healthy
    ? `<div class="verdict-row"><span class="badge ok">PATH OK</span><span>${esc(data.path_diagnosis.summary)}</span></div>`
    : data.path_diagnosis.issues.map(i => `
        <div class="case-card" style="border-color:rgba(245,158,11,0.4)">
          <div><span class="badge warn">${esc(i.severity.toUpperCase())}</span> <b>${esc(i.title)}</b></div>
          <div style="font-size:12px;color:var(--muted);margin-top:4px">${esc(i.cause)}</div>
          <pre class="out">${esc(i.recovery)}</pre>
        </div>`).join("");

  const compHtml = Object.entries(data.compilers).map(([name, path]) => `
    <div class="comp-pill">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <b>${esc(name.toUpperCase())}</b>
        <span class="badge ${path ? "ok" : "warn"}">${path ? "Ready" : "Missing"}</span>
      </div>
      <div style="font-size:11px;color:var(--muted);margin-top:4px;word-break:break-all">${esc(path || "Not on PATH")}</div>
    </div>`).join("");

  const changesHtml = (data.changelog || []).slice(0, 3).map(rel => `
    <div class="case-card">
      <div style="display:flex;justify-content:space-between"><b>${esc(rel.version)}</b><span class="label-sm">${esc(rel.date)}</span></div>
      <ul style="margin:6px 0 0 16px;padding:0;font-size:12.5px;color:#cbd5e1">
        ${rel.items.slice(0, 5).map(it => `<li><b>${esc(it.section)}:</b> ${esc(it.text)}</li>`).join("")}
      </ul>
    </div>`).join("");

  body.innerHTML = `
    <div class="label-sm">Environment &amp; Sandbox</div>
    <div class="verdict-row" style="margin-top:6px">
      <span>Engine: <b>${esc(data.engine.name)}</b> (${esc(data.engine.precision)})</span>
      <button id="btnCleanCache">Clean Cache (${data.cache_count})</button>
    </div>
    ${pathHtml}
    <div class="label-sm" style="margin-top:10px">Detected Compilers</div>
    <div class="compiler-grid">${compHtml}</div>
    <div class="label-sm">What's New (Local CHANGELOG.md)</div>
    <div style="margin-top:6px">${changesHtml || "<div style='color:var(--muted)'>No local changelog entries found.</div>"}</div>
  `;

  document.getElementById("btnCleanCache").addEventListener("click", async () => {
    const res = await api("/api/cache/clean", "POST", {});
    document.getElementById("btnCleanCache").textContent = `Cleaned (${res.removed})`;
  });
  document.getElementById("systemModal").classList.add("open");
}

async function runSingle() {
  const pill = document.getElementById("summaryPill");
  const out = document.getElementById("resultsBody");
  pill.className = "badge"; pill.textContent = "Running...";
  try {
    const res = await api("/api/run", "POST", {
      lang: document.getElementById("langSelect").value,
      code: document.getElementById("codeEditor").value,
      stdin: document.getElementById("singleStdin").value,
      time_limit_ms: Number(document.getElementById("timeLimit").value),
      memory_limit_mb: Number(document.getElementById("memLimit").value),
    });
    pill.className = res.is_success ? "badge ok" : "badge err";
    pill.textContent = `${res.status} • ${res.cpu_time_ms}ms • ${res.peak_memory_mb}MB`;
    out.innerHTML = `
      <div class="verdict-row"><span>Exit Code: <b>${res.exit_code}</b></span><span>Engine: ${esc(res.engine)}</span></div>
      <div class="label-sm">Stdout</div>
      <pre class="out">${esc(res.stdout || "(empty)")}</pre>
      ${res.stderr ? `<div class="label-sm" style="margin-top:8px">Stderr</div><pre class="out" style="color:#fca5a5">${esc(res.stderr)}</pre>` : ""}
      ${res.error_message ? `<div class="label-sm" style="margin-top:8px">Error</div><pre class="out" style="color:#fca5a5">${esc(res.error_message)}</pre>` : ""}
    `;
  } catch (err) {
    pill.className = "badge err"; pill.textContent = "Error";
    out.innerHTML = `<pre class="out" style="color:#fca5a5">${esc(err.message)}</pre>`;
  }
}

async function runTests() {
  const pill = document.getElementById("summaryPill");
  const out = document.getElementById("resultsBody");
  pill.className = "badge"; pill.textContent = "Evaluating...";
  try {
    const res = await api("/api/test", "POST", {
      lang: document.getElementById("langSelect").value,
      code: document.getElementById("codeEditor").value,
      cases,
      mode: document.getElementById("checkerMode").value,
      time_limit_ms: Number(document.getElementById("timeLimit").value),
      memory_limit_mb: Number(document.getElementById("memLimit").value),
    });
    const allPass = res.passed === res.total;
    pill.className = allPass ? "badge ok" : "badge err";
    pill.textContent = `${res.passed}/${res.total} ${res.overall_verdict} • ${res.total_time_ms}ms • ${res.max_memory_mb}MB`;
    out.innerHTML = res.results.map(r => {
      const ok = r.verdict === "ACCEPTED";
      return `
        <div class="case-card">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <span><span class="badge ${ok ? "ok" : "err"}">${esc(r.verdict)}</span> <b>${esc(r.case_name)}</b></span>
            <span class="label-sm">${r.cpu_time_ms}ms • ${r.peak_memory_mb}MB</span>
          </div>
          ${r.diff_message ? `<pre class="out" style="color:#fde68a">${esc(r.diff_message)}</pre>` : ""}
          ${r.error_message ? `<pre class="out" style="color:#fca5a5">${esc(r.error_message)}</pre>` : ""}
        </div>`;
    }).join("");
  } catch (err) {
    pill.className = "badge err"; pill.textContent = "Error";
    out.innerHTML = `<pre class="out" style="color:#fca5a5">${esc(err.message)}</pre>`;
  }
}

async function runFuzz() {
  const pill = document.getElementById("summaryPill");
  const out = document.getElementById("resultsBody");
  pill.className = "badge"; pill.textContent = "Fuzzing...";
  try {
    const res = await api("/api/fuzz", "POST", {
      lang: document.getElementById("langSelect").value,
      code: document.getElementById("codeEditor").value,
      oracle_code: document.getElementById("oracleCode").value,
      iterations: Number(document.getElementById("fuzzIter").value),
      workers: Number(document.getElementById("fuzzWorkers").value),
      minimize: document.getElementById("fuzzMin").checked,
      mode: document.getElementById("checkerMode").value,
      time_limit_ms: Number(document.getElementById("timeLimit").value),
      memory_limit_mb: Number(document.getElementById("memLimit").value),
    });
    pill.className = res.found_bug ? "badge err" : "badge ok";
    pill.textContent = res.found_bug ? `Bug at iter ${res.failing_iteration}` : `Passed ${res.iterations_run} iters`;
    out.innerHTML = res.found_bug ? `
      <div class="verdict-row"><span class="badge err">BUG FOUND</span><span>Iteration ${res.failing_iteration}</span></div>
      ${res.error_message ? `<pre class="out" style="color:#fca5a5">${esc(res.error_message)}</pre>` : ""}
      <div class="label-sm" style="margin-top:8px">Failing Input</div>
      <pre class="out">${esc(res.failing_input || "")}</pre>
      ${res.minimized_input ? `<div class="label-sm" style="margin-top:8px">Minimized Counterexample</div><pre class="out" style="color:#86efac">${esc(res.minimized_input)}</pre>` : ""}
    ` : `<div class="verdict-row"><span class="badge ok">CLEAN</span><span>All ${res.iterations_run} fuzz iterations passed.</span></div>`;
  } catch (err) {
    pill.className = "badge err"; pill.textContent = "Error";
    out.innerHTML = `<pre class="out" style="color:#fca5a5">${esc(err.message)}</pre>`;
  }
}

async function init() {
  snapshot = await api("/api/status");
  templates = snapshot.templates;
  cases = snapshot.default_testcases;

  document.getElementById("versionBadge").textContent = `v${snapshot.version}`;
  document.getElementById("engineBadge").textContent = `Engine: ${snapshot.engine.name}`;
  const hb = document.getElementById("healthBadge");
  hb.className = snapshot.path_diagnosis.healthy ? "badge ok" : "badge warn";
  hb.textContent = snapshot.path_diagnosis.healthy ? "PATH OK" : "PATH Issue";

  const ed = document.getElementById("codeEditor");
  ed.value = templates.py.code;
  updateGutter();
  renderCases();

  if (snapshot.show_welcome) {
    renderSystemModal(snapshot, true);
  }
}

document.getElementById("langSelect").addEventListener("change", e => {
  const t = templates[e.target.value];
  if (t) {
    document.getElementById("codeEditor").value = t.code;
    updateGutter();
  }
});

const ed = document.getElementById("codeEditor");
ed.addEventListener("input", updateGutter);
ed.addEventListener("scroll", () => {
  document.getElementById("gutter").scrollTop = ed.scrollTop;
});
ed.addEventListener("keydown", e => {
  if (e.key === "Tab") {
    e.preventDefault();
    const s = ed.selectionStart, end = ed.selectionEnd;
    ed.value = ed.value.substring(0, s) + "    " + ed.value.substring(end);
    ed.selectionStart = ed.selectionEnd = s + 4;
    updateGutter();
  } else if (e.ctrlKey && e.key === "Enter") {
    e.preventDefault();
    runTests();
  }
});

document.querySelectorAll(".tab").forEach(tab => {
  tab.addEventListener("click", e => {
    document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
    e.currentTarget.classList.add("active");
    const name = e.currentTarget.dataset.tab;
    ["cases", "stdin", "fuzz"].forEach(n => {
      document.getElementById(`tab-${n}`).style.display = n === name ? "block" : "none";
    });
    document.getElementById("btnAddCase").style.display = name === "cases" ? "inline-flex" : "none";
  });
});

document.getElementById("btnAddCase").addEventListener("click", () => {
  cases.push({ name: `case_${String(cases.length + 1).padStart(2, "0")}`, stdin: "", expected: "" });
  renderCases();
});
document.getElementById("btnRunSingle").addEventListener("click", runSingle);
document.getElementById("btnRunTests").addEventListener("click", runTests);
document.getElementById("btnRunFuzz").addEventListener("click", runFuzz);
document.getElementById("btnSystem").addEventListener("click", async () => {
  snapshot = await api("/api/status");
  renderSystemModal(snapshot, false);
});
document.getElementById("btnCloseModal").addEventListener("click", async () => {
  document.getElementById("systemModal").classList.remove("open");
  await api("/api/welcome/dismiss", "POST", {});
});
document.getElementById("btnShortcut").addEventListener("click", async () => {
  try {
    const res = await api("/api/shortcut", "POST", {});
    document.getElementById("summaryPill").className = "badge ok";
    document.getElementById("summaryPill").textContent = "Shortcut Created";
    document.getElementById("resultsBody").innerHTML = `<div class="verdict-row"><span>${esc(res.message)}</span></div>`;
  } catch (err) {
    document.getElementById("summaryPill").className = "badge err";
    document.getElementById("summaryPill").textContent = err.message;
  }
});
document.getElementById("btnExit").addEventListener("click", async () => {
  try { await api("/api/shutdown", "POST", {}); } catch (_) {}
  window.close();
});

init().catch(err => {
  document.getElementById("resultsBody").innerHTML = `<pre class="out" style="color:#fca5a5">${esc(err.message)}</pre>`;
});
</script>
</body>
</html>
"""
