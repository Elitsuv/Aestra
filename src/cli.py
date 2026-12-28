from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from src.checker import BaseChecker, CheckerMode, FloatToleranceChecker, OutputChecker
from src.compiler import CompilationError, CompilerManager
from src.config import ExecutionLimits
from src.engine import NativeEngine, get_engine
from src.path_diagnostics import collect_path_diagnosis
from src.quickstart import (
    SUPPORTED_LANGUAGES,
    check_language_compiler_ready,
    create_solution_workspace,
    find_candidate_sources,
    get_preferred_language,
    is_aestra_discoverable_on_path,
    normalize_language,
    read_multiline_terminal_input,
    set_preferred_language,
)
from src.runner import BatchRunner
from src.sdk import Fuzzer, Minimizer


def _load_version() -> str:
    """Loads package version from pyproject.toml or installed package metadata."""
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    if pyproject.is_file():
        try:
            text = pyproject.read_text(encoding="utf-8")
            match = re.search(
                r'^\[project\]\s*(?:.*\n)*?version\s*=\s*"([^"]+)"',
                text,
                flags=re.MULTILINE,
            )
            if match:
                return match.group(1).strip()
        except OSError:
            pass
    try:
        return importlib.metadata.version("aestra")
    except importlib.metadata.PackageNotFoundError:
        return "0.2.1"


VERSION = _load_version()


def _discover_default_cases_dir(source_path: Path) -> Path | None:
    """Finds default testcases directory ('cases', 'testcases', 'tests') relative to source or cwd."""
    candidates = ["cases", "testcases", "tests"]
    # Check adjacent to the source file first
    source_parent = source_path.resolve().parent
    for name in candidates:
        candidate = source_parent / name
        if candidate.is_dir():
            return candidate

    # Check relative to current working directory
    cwd = Path.cwd()
    for name in candidates:
        candidate = cwd / name
        if candidate.is_dir():
            return candidate

    return None


def _parse_version(v: str) -> tuple[int, ...]:
    clean = v.lstrip("v").strip()
    try:
        return tuple(int(x) for x in clean.split("."))
    except ValueError:
        return (0, 0, 0)


def check_for_updates() -> str | None:
    """Checks GitHub releases for updates with 24h cache and 1s timeout (0 user data)."""
    try:
        cache_dir = Path(".aestra")
        cache_file = cache_dir / "update_cache.json"
        now = time.time()

        if cache_file.exists():
            try:
                cache_data = json.loads(cache_file.read_text(encoding="utf-8"))
                if now - cache_data.get("timestamp", 0) < 86400:
                    cached_tag = str(cache_data.get("latest_tag", ""))
                    if cached_tag and _parse_version(cached_tag) > _parse_version(
                        VERSION
                    ):
                        return cached_tag
                    return None
            except (OSError, ValueError, TypeError, KeyError):
                pass

        url = "https://api.github.com/repos/Elitsuv/aestra/releases/latest"
        req = urllib.request.Request(url, headers={"User-Agent": "Aestra-CLI"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            latest_tag = str(data.get("tag_name", "")).strip()

            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(
                    json.dumps({"timestamp": now, "latest_tag": latest_tag}),
                    encoding="utf-8",
                )
            except OSError:
                pass

            if latest_tag and _parse_version(latest_tag) > _parse_version(VERSION):
                return latest_tag
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        pass

    return None


def _enable_windows_ansi() -> None:
    """Enables virtual terminal processing on Windows consoles via Win32 API."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        h_stdout = kernel32.GetStdHandle(-11)
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(h_stdout, ctypes.byref(mode)):
            kernel32.SetConsoleMode(h_stdout, mode.value | 0x0004)
    except (AttributeError, OSError):
        pass


class Color:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"
    WHITE = "\033[97m"
    GRAY = "\033[90m"

    _enabled: bool = True

    @classmethod
    def is_enabled(cls) -> bool:
        return cls._enabled

    @classmethod
    def disable(cls) -> None:
        cls._enabled = False
        cls.RESET = ""
        cls.BOLD = ""
        cls.DIM = ""
        cls.RED = ""
        cls.GREEN = ""
        cls.YELLOW = ""
        cls.BLUE = ""
        cls.MAGENTA = ""
        cls.CYAN = ""
        cls.WHITE = ""
        cls.GRAY = ""
        _refresh_banner()

    @classmethod
    def enable(cls) -> None:
        cls._enabled = True
        cls.RESET = "\033[0m"
        cls.BOLD = "\033[1m"
        cls.DIM = "\033[2m"
        cls.RED = "\033[91m"
        cls.GREEN = "\033[92m"
        cls.YELLOW = "\033[93m"
        cls.BLUE = "\033[94m"
        cls.MAGENTA = "\033[95m"
        cls.CYAN = "\033[96m"
        cls.WHITE = "\033[97m"
        cls.GRAY = "\033[90m"
        _refresh_banner()


ASCII_LOGO = r"""
    ___    ______ _____ _______ ____   ___ 
   /   |  / ____// ___//_  __// __ \ /   |
  / /| | / __/   \__ \  / /  / /_/ // /| |
 / ___ |/ /___  ___/ / / /  / _, _// ___ |
/_/  |_/_____/ /____/ /_/  /_/ |_|/_/  |_|"""

BANNER = f"""{Color.CYAN}{Color.BOLD}{ASCII_LOGO}{Color.RESET}
  {Color.GRAY}Deterministic CP Execution Sandbox & Fuzzer  •  {Color.YELLOW}v{VERSION}{Color.RESET}
"""

SHELL_HEADER = BANNER


def _refresh_banner() -> None:
    global BANNER, SHELL_HEADER
    BANNER = f"""{Color.CYAN}{Color.BOLD}{ASCII_LOGO}{Color.RESET}
  {Color.GRAY}Deterministic CP Execution Sandbox & Fuzzer  •  {Color.YELLOW}v{VERSION}{Color.RESET}
"""
    SHELL_HEADER = BANNER


if os.environ.get("NO_COLOR") is not None:
    Color.disable()


_ASCII_CONSOLE_TRANSLATION = str.maketrans(
    {
        "╭": "+",
        "╮": "+",
        "╰": "+",
        "╯": "+",
        "─": "-",
        "│": "|",
        "•": "*",
        "★": "*",
        "✦": "*",
        "❯": ">",
    }
)


def _safe_console_text(text: str) -> str:
    """Renders text safely on non-UTF8 consoles (e.g., Windows cp1252) without encoding crashes."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
        return text
    except (UnicodeEncodeError, LookupError):
        translated = text.translate(_ASCII_CONSOLE_TRANSLATION)
        return translated.encode(encoding, errors="replace").decode(
            encoding, errors="replace"
        )


def _clean_path_input(raw: str | Path) -> Path:
    if isinstance(raw, Path):
        return raw
    cleaned = raw.strip()
    if cleaned.startswith("&"):
        cleaned = cleaned[1:].strip()
    cleaned = cleaned.strip("'").strip('"').strip()
    return Path(cleaned)


def _validate_source_file(path: Path) -> str | None:
    """Validates that a target path exists, is a regular file, and contains non-empty source code."""
    if not path.exists():
        return f"Target '{path}' not found."
    if not path.is_file():
        return f"Target '{path}' is a directory, not a file."
    try:
        file_size = path.stat().st_size
        if file_size == 0:
            return (
                f"{path.name} is empty (0 bytes). Add your solution code and run again."
            )

        source_exts = (
            CompilerManager.SOURCE_EXTENSIONS | CompilerManager.PYTHON_EXTENSIONS
        )
        if path.suffix.lower() in source_exts:
            saw_bom = False
            saw_non_ws = False
            with open(path, "rb") as f:
                first_chunk = True
                while chunk := f.read(65536):
                    if first_chunk:
                        first_chunk = False
                        if chunk.startswith(b"\xef\xbb\xbf"):
                            saw_bom = True
                            chunk = chunk[3:]
                    if chunk.strip(b" \t\r\n\v\f"):
                        saw_non_ws = True
                        break

            if not saw_non_ws:
                if saw_bom and file_size == 3:
                    return (
                        f"{path.name} contains only a UTF-8 BOM. "
                        "Add your solution code and run again."
                    )
                return (
                    f"{path.name} contains only whitespace. "
                    "Add your solution code and run again."
                )
    except OSError as err:
        return f"Cannot read '{path}': {err}"
    return None


def _resolve_target_path(
    raw_binary: str | None,
    command: str,
    args: argparse.Namespace,
    *,
    allow_interactive_pick: bool = False,
) -> tuple[Path | None, str | None]:
    """Resolves a CLI target path or auto-discovers candidates when path is omitted."""
    if raw_binary is not None and raw_binary.strip():
        return _clean_path_input(raw_binary), None

    preferred_lang = get_preferred_language()
    candidates = find_candidate_sources(preferred_lang=preferred_lang)
    is_json = bool(getattr(args, "json", False))

    if len(candidates) == 1:
        chosen = candidates[0]
        if not is_json:
            print(
                f"  {Color.CYAN}[Auto-detected]{Color.RESET} Using source file '{chosen.name}'"
            )
        return chosen, None

    if len(candidates) > 1:
        names = ", ".join(p.name for p in candidates[:5])
        if allow_interactive_pick and not is_json and sys.stdin.isatty():
            print(f"  {Color.CYAN}Multiple source files found:{Color.RESET}")
            for idx, cand in enumerate(candidates, start=1):
                print(f"    [{idx}] {cand.name}")
            picked = input("  Choose number or enter file path: ").strip()
            if picked.isdigit() and 1 <= int(picked) <= len(candidates):
                return candidates[int(picked) - 1], None
            if picked:
                return _clean_path_input(picked), None

        return None, (
            f"No file path provided. Multiple source files found in current directory "
            f"({names}). Specify one: aestra {command} <file>"
        )

    return None, (
        "No file path provided and no solution files (.cpp, .py, .c, .rs, .go) "
        "were found in this directory. Run 'aestra new' to pick a language and add "
        f"code in the terminal, or pass a file path: aestra {command} <file>"
    )


def _emit_quickstart_json_error(message: str, args: argparse.Namespace) -> int:
    if getattr(args, "json", False):
        print(json.dumps({"ok": False, "error_message": message}, indent=2))
    else:
        print(f"Error: {message}", file=sys.stderr)
    return 1


def lang_command(args: argparse.Namespace) -> int:
    """Inspects or sets the default competitive programming language."""
    raw_lang = getattr(args, "language", None)
    is_json = bool(getattr(args, "json", False))

    if raw_lang:
        try:
            canonical = set_preferred_language(raw_lang)
        except ValueError as err:
            return _emit_quickstart_json_error(str(err), args)
        spec = SUPPORTED_LANGUAGES[canonical]
        ready, compiler_path = check_language_compiler_ready(canonical)
        if is_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "default_language": canonical,
                        "display_name": spec.display_name,
                        "extension": spec.extension,
                        "compiler_ready": ready,
                        "compiler_path": compiler_path,
                    },
                    indent=2,
                )
            )
            return 0
        print(
            f"  {Color.GREEN}[Default Language]{Color.RESET} Set to "
            f"{Color.BOLD}{spec.display_name}{Color.RESET} ({spec.extension})"
        )
        if ready:
            print(f"  {Color.GRAY}Toolchain ready: {compiler_path}{Color.RESET}")
        else:
            print(
                f"  {Color.YELLOW}[Warning]{Color.RESET} No {spec.compiler_key} compiler "
                "found on PATH. Run 'aestra doctor' for details."
            )
        return 0

    current = get_preferred_language()
    if is_json:
        langs_payload = {}
        for key, spec in SUPPORTED_LANGUAGES.items():
            ready, compiler_path = check_language_compiler_ready(key)
            langs_payload[key] = {
                "display_name": spec.display_name,
                "extension": spec.extension,
                "compiler_ready": ready,
                "compiler_path": compiler_path,
            }
        print(
            json.dumps(
                {
                    "ok": True,
                    "default_language": current,
                    "supported_languages": langs_payload,
                },
                indent=2,
            )
        )
        return 0

    current_label = (
        f"{SUPPORTED_LANGUAGES[current].display_name} ({current})"
        if current in SUPPORTED_LANGUAGES
        else "Not set"
    )
    print(f"\n  {Color.CYAN}Default Language:{Color.RESET} {current_label}")
    print("  Supported languages:")
    for key, spec in SUPPORTED_LANGUAGES.items():
        ready, _ = check_language_compiler_ready(key)
        badge = (
            f"{Color.GREEN}ready{Color.RESET}"
            if ready
            else f"{Color.YELLOW}compiler missing{Color.RESET}"
        )
        marker = "*" if key == current else " "
        print(
            f"  {marker} {Color.BOLD}{key:<4}{Color.RESET} {spec.display_name:<14} ({spec.extension})  [{badge}]"
        )
    print(f"\n  {Color.GRAY}Set default with: aestra lang cpp{Color.RESET}\n")
    return 0


def _prompt_language_choice(default_lang: str | None) -> str:
    keys = list(SUPPORTED_LANGUAGES.keys())
    print(f"\n  {Color.CYAN}Select Language:{Color.RESET}")
    for idx, key in enumerate(keys, start=1):
        spec = SUPPORTED_LANGUAGES[key]
        ready, _ = check_language_compiler_ready(key)
        status = "ready" if ready else "compiler not found"
        default_tag = " [default]" if key == default_lang else ""
        print(
            f"    [{idx}] {spec.display_name:<14} ({spec.extension}) - {status}{default_tag}"
        )

    fallback = default_lang if default_lang in SUPPORTED_LANGUAGES else "py"
    raw = input(
        f"  Choose language [1-{len(keys)} or name, default '{fallback}']: "
    ).strip()
    if not raw:
        return fallback
    if raw.isdigit() and 1 <= int(raw) <= len(keys):
        return keys[int(raw) - 1]
    resolved = normalize_language(raw)
    if resolved is not None:
        return resolved
    print(f"  {Color.YELLOW}Unrecognized '{raw}', using '{fallback}'.{Color.RESET}")
    return fallback


def new_command(args: argparse.Namespace) -> int:
    """Creates a solution file (and optional testcases) directly from the terminal."""
    code, _created_path = _execute_new_workflow(args)
    return code


def _execute_new_workflow(args: argparse.Namespace) -> tuple[int, Path | None]:
    """Runs the terminal solution-creation workflow and returns (exit_code, created_path)."""
    is_json = bool(getattr(args, "json", False))
    raw_lang = getattr(args, "lang", None)
    saved_lang = get_preferred_language()

    if raw_lang:
        lang = normalize_language(raw_lang)
        if lang is None:
            supported = ", ".join(SUPPORTED_LANGUAGES.keys())
            return (
                _emit_quickstart_json_error(
                    f"Unsupported language '{raw_lang}'. Choose one of: {supported}",
                    args,
                ),
                None,
            )
    elif (
        getattr(args, "template", False)
        or getattr(args, "code", None) is not None
        or is_json
    ):
        lang = saved_lang or "py"
    else:
        lang = _prompt_language_choice(saved_lang)

    if getattr(args, "set_default", False) or saved_lang is None:
        set_preferred_language(lang)

    spec = SUPPORTED_LANGUAGES[lang]
    raw_filename = getattr(args, "file", None)
    if (
        raw_filename is None
        and not is_json
        and not getattr(args, "template", False)
        and getattr(args, "code", None) is None
        and not getattr(args, "paste", False)
    ):
        entered_name = input(
            f"  Filename [default: solution{spec.extension}]: "
        ).strip()
        if entered_name:
            raw_filename = entered_name

    code_text: str | None = getattr(args, "code", None)
    use_paste = bool(getattr(args, "paste", False))
    use_template = bool(getattr(args, "template", False))

    if code_text is None and use_paste:
        code_text = read_multiline_terminal_input(
            f"  {Color.CYAN}Paste/type your {spec.display_name} code below.{Color.RESET}\n"
            f"  {Color.GRAY}Finish on a new line with 'END' (leave empty to use starter template):{Color.RESET}"
        )
    elif code_text is None and not use_template and not is_json:
        mode = input(
            "  Code entry: [1] Paste/type in terminal  [2] Starter template [default: 1]: "
        ).strip()
        if mode != "2":
            code_text = read_multiline_terminal_input(
                f"  {Color.CYAN}Paste/type your {spec.display_name} code below.{Color.RESET}\n"
                f"  {Color.GRAY}Finish on a new line with 'END' (leave empty to use starter template):{Color.RESET}"
            )

    sample_in: str | None = getattr(args, "sample_in", None)
    sample_out: str | None = getattr(args, "sample_out", None)
    if (
        sample_in is None
        and sample_out is None
        and not use_template
        and not is_json
        and not getattr(args, "no_cases", False)
    ):
        add_case = (
            input("  Add sample testcase (cases/01.in & 01.out)? [y/N]: ")
            .strip()
            .lower()
        )
        if add_case in ("y", "yes"):
            sample_in = read_multiline_terminal_input(
                f"  {Color.CYAN}Sample input (finish with 'END'):{Color.RESET}"
            )
            sample_out = read_multiline_terminal_input(
                f"  {Color.CYAN}Expected output (finish with 'END'):{Color.RESET}"
            )

    overwrite = bool(getattr(args, "force", False))
    try:
        sol_path, cases_dir, created_case = create_solution_workspace(
            language=lang,
            filename=raw_filename,
            code=code_text,
            sample_input=sample_in,
            sample_expected=sample_out,
            overwrite=overwrite,
        )
    except FileExistsError as err:
        if not is_json and not overwrite:
            resp = (
                input(f"  {Color.YELLOW}{err}{Color.RESET}\n  Overwrite? [y/N]: ")
                .strip()
                .lower()
            )
            if resp in ("y", "yes"):
                sol_path, cases_dir, created_case = create_solution_workspace(
                    language=lang,
                    filename=raw_filename,
                    code=code_text,
                    sample_input=sample_in,
                    sample_expected=sample_out,
                    overwrite=True,
                )
            else:
                return 1, None
        else:
            return _emit_quickstart_json_error(str(err), args), None
    except (ValueError, OSError) as err:
        return _emit_quickstart_json_error(str(err), args), None

    ready, compiler_path = check_language_compiler_ready(lang)

    if is_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "language": lang,
                    "file": str(sol_path),
                    "cases_dir": str(cases_dir) if cases_dir else None,
                    "case_created": created_case,
                    "compiler_ready": ready,
                    "compiler_path": compiler_path,
                },
                indent=2,
            )
        )
        return 0, sol_path

    print(f"\n  {Color.GREEN}[Created]{Color.RESET} {sol_path} ({spec.display_name})")
    if created_case and cases_dir is not None:
        print(f"  {Color.GREEN}[Created]{Color.RESET} Sample testcase in {cases_dir}")
    if not ready:
        print(
            f"  {Color.YELLOW}[Warning]{Color.RESET} {spec.compiler_key} compiler not found on PATH. "
            "Run 'aestra doctor' for installation diagnostics."
        )

    if getattr(args, "test", False):
        return (
            test_command(
                argparse.Namespace(
                    binary=str(sol_path),
                    cases=str(cases_dir) if cases_dir else None,
                    mode="token",
                    time_limit=2000,
                    memory_limit=512,
                    workers=1,
                    json=False,
                )
            ),
            sol_path,
        )
    if getattr(args, "run", False):
        return (
            run_command(
                argparse.Namespace(
                    binary=str(sol_path),
                    input="",
                    time_limit=2000,
                    memory_limit=512,
                    json=False,
                )
            ),
            sol_path,
        )

    print(
        f"  {Color.GRAY}Next: run 'aestra test {sol_path.name}' or 'aestra run {sol_path.name}'{Color.RESET}\n"
    )
    return 0, sol_path


def _emit_cli_error(command: str, message: str, args: argparse.Namespace) -> int:
    """Emits a pre-execution error respecting --json contracts and NO_COLOR."""
    if getattr(args, "json", False):
        engine = get_engine()
        payload: dict[str, object]
        if command == "run":
            payload = {
                "status": "ERROR",
                "is_success": False,
                "cpu_time_ms": 0.0,
                "peak_memory_mb": 0.0,
                "exit_code": 1,
                "stdout": "",
                "stderr": message,
                "error_message": message,
                "engine": engine.engine_name,
                "engine_precision": engine.precision_disclosure,
            }
        elif command == "test":
            payload = {
                "overall_verdict": "ERROR",
                "passed": 0,
                "total": 0,
                "total_cpu_time_ms": 0.0,
                "max_peak_memory_mb": 0.0,
                "is_all_passed": False,
                "error_message": message,
                "engine": engine.engine_name,
                "engine_precision": engine.precision_disclosure,
                "results": [],
            }
        else:
            payload = {
                "found_bug": False,
                "iterations_run": 0,
                "failing_input": None,
                "minimized_input": None,
                "oracle_output": None,
                "error_message": message,
                "engine": engine.engine_name,
                "engine_precision": engine.precision_disclosure,
            }
        print(json.dumps(payload, indent=2))
        return 1

    print(f"{Color.RED}error:{Color.RESET} {message}", file=sys.stderr)
    return 1


def run_command(args: argparse.Namespace) -> int:
    resolved, resolve_err = _resolve_target_path(
        getattr(args, "binary", None), "run", args
    )
    if resolved is None:
        err_msg = resolve_err or "No target file specified."
        if getattr(args, "json", False):
            payload = {
                "status": "ERROR",
                "is_success": False,
                "cpu_time_ms": 0.0,
                "peak_memory_mb": 0.0,
                "exit_code": 1,
                "stdout": "",
                "stderr": err_msg,
                "error_message": err_msg,
                "engine": get_engine().engine_name,
                "engine_precision": get_engine().precision_disclosure,
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"Error: {err_msg}", file=sys.stderr)
        return 1

    raw_path = resolved
    validation_err = _validate_source_file(raw_path)
    if validation_err:
        return _emit_cli_error("run", validation_err, args)

    try:
        comp_res = CompilerManager.prepare(raw_path)
        source_path = comp_res.executable_path
        if not comp_res.cached and not getattr(args, "json", False):
            print(
                f"  {Color.CYAN}[Compiled]{Color.RESET} {raw_path.name} -> {source_path.name}"
            )
    except CompilationError as e:
        if getattr(args, "json", False):
            return _emit_cli_error("run", e.message, args)
        print(
            f"\n  {Color.RED}[COMPILATION_ERROR]{Color.RESET}\n{e.message}",
            file=sys.stderr,
        )
        return 1

    engine = get_engine()
    limits = ExecutionLimits(
        time_limit_ms=args.time_limit,
        memory_limit_mb=args.memory_limit,
    )

    input_data = args.input if args.input is not None else ""
    result = engine.execute(source_path, limits, input_data=input_data)

    if getattr(args, "json", False):
        payload = {
            "status": result.status.value,
            "is_success": result.is_success,
            "cpu_time_ms": round(result.cpu_time_ms, 2),
            "peak_memory_mb": round(result.peak_memory_mb, 2),
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "error_message": result.error_message,
            "engine": engine.engine_name,
            "engine_precision": engine.precision_disclosure,
        }
        print(json.dumps(payload, indent=2))
        return 0 if result.is_success else 1

    status_color = Color.GREEN if result.is_success else Color.RED
    print(
        f"\n  {Color.CYAN}+-- [Telemetry] ----------------------------------------------+{Color.RESET}"
    )
    print(f"  |  Status     : {status_color}{result.status.value:<46}{Color.RESET} |")
    print(
        f"  |  CPU Time   : {Color.BOLD}{f'{result.cpu_time_ms:.1f}ms':<46}{Color.RESET} |"
    )
    print(
        f"  |  Peak Memory: {Color.BOLD}{f'{result.peak_memory_mb:.1f}MB':<46}{Color.RESET} |"
    )
    print(f"  |  Exit Code  : {result.exit_code!s:<46} |")
    print(f"  |  Engine     : {engine.disclosure_label:<46} |")
    print(
        f"  {Color.CYAN}+-------------------------------------------------------------+{Color.RESET}"
    )

    if input_data:
        print(f"\n{Color.YELLOW}[Input (stdin)]{Color.RESET}")
        print(input_data.rstrip())

    if result.stdout:
        print(f"\n{Color.GREEN}[Output]{Color.RESET}")
        print(result.stdout.rstrip())
    if result.stderr:
        print(f"\n{Color.RED}[Error]{Color.RESET}", file=sys.stderr)
        print(result.stderr.rstrip(), file=sys.stderr)

    return 0 if result.is_success else 1


def test_command(args: argparse.Namespace) -> int:
    resolved, resolve_err = _resolve_target_path(
        getattr(args, "binary", None), "test", args
    )
    if resolved is None:
        err_msg = resolve_err or "No target file specified."
        if getattr(args, "json", False):
            engine = get_engine()
            payload = {
                "overall_verdict": "ERROR",
                "passed": 0,
                "total": 0,
                "total_cpu_time_ms": 0.0,
                "max_peak_memory_mb": 0.0,
                "is_all_passed": False,
                "error_message": err_msg,
                "engine": engine.engine_name,
                "engine_precision": engine.precision_disclosure,
                "results": [],
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"Error: {err_msg}", file=sys.stderr)
        return 1

    raw_path = resolved
    validation_err = _validate_source_file(raw_path)
    if validation_err:
        return _emit_cli_error("test", validation_err, args)

    try:
        comp_res = CompilerManager.prepare(raw_path)
        source_path = comp_res.executable_path
        if not comp_res.cached and not getattr(args, "json", False):
            print(
                f"  {Color.CYAN}[Compiled]{Color.RESET} {raw_path.name} -> {source_path.name}"
            )
    except CompilationError as e:
        if getattr(args, "json", False):
            return _emit_cli_error("test", e.message, args)
        print(
            f"\n  {Color.RED}[COMPILATION_ERROR]{Color.RESET}\n{e.message}",
            file=sys.stderr,
        )
        return 1

    cases_dir_arg = getattr(args, "cases", None)
    if cases_dir_arg:
        cases_dir = _clean_path_input(cases_dir_arg)
    else:
        discovered = _discover_default_cases_dir(raw_path)
        if discovered is not None:
            cases_dir = discovered
        else:
            return _emit_cli_error(
                "test",
                "No cases directory specified with --cases, and none of "
                "('cases/', 'testcases/', 'tests/') were auto-discovered.",
                args,
            )

    if not cases_dir.is_dir():
        return _emit_cli_error(
            "test", f"Cases directory '{cases_dir}' not found.", args
        )

    mode_str = args.mode.lower()
    epsilon_val = getattr(args, "epsilon", 1e-4)
    checker: BaseChecker
    if mode_str == "float":
        checker = FloatToleranceChecker(epsilon=epsilon_val)
        mode = CheckerMode.TOKEN
    else:
        mode_map = {
            "token": CheckerMode.TOKEN,
            "exact": CheckerMode.EXACT,
            "ignore_whitespace": CheckerMode.IGNORE_WHITESPACE,
        }
        mode = mode_map.get(mode_str, CheckerMode.TOKEN)
        checker = OutputChecker(mode=mode)

    limits = ExecutionLimits(
        time_limit_ms=args.time_limit,
        memory_limit_mb=args.memory_limit,
    )

    runner = BatchRunner()
    cases = runner.discover_test_cases(cases_dir)
    if not cases:
        return _emit_cli_error(
            "test",
            f"No test cases (*.in with matching *.out/*.ans) found in '{cases_dir}'.",
            args,
        )

    workers = getattr(args, "workers", 1) or 1
    worker_label = f", {workers} workers" if workers > 1 else ""

    if getattr(args, "json", False):
        batch_res = (
            runner.evaluate_cases(
                source_path,
                cases,
                limits,
                mode=mode,
                checker=checker,
                workers=workers,
            )
            if hasattr(runner, "evaluate_cases")
            else runner.run_batch(
                source_path, cases_dir, limits, mode=mode, checker=checker
            )
        )
        payload = {
            "overall_verdict": batch_res.overall_verdict,
            "passed": batch_res.passed,
            "total": batch_res.total,
            "total_cpu_time_ms": round(batch_res.total_cpu_time_ms, 2),
            "max_peak_memory_mb": round(batch_res.max_peak_memory_mb, 2),
            "is_all_passed": batch_res.passed == batch_res.total,
            "engine": runner.engine.engine_name,
            "engine_precision": runner.engine.precision_disclosure,
            "results": [
                {
                    "case_name": r.case_name,
                    "verdict": r.verdict,
                    "cpu_time_ms": round(r.cpu_time_ms, 2),
                    "peak_memory_mb": round(r.peak_memory_mb, 2),
                    "diff": r.diff,
                    "is_accepted": r.is_accepted,
                }
                for r in batch_res.results
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0 if batch_res.passed == batch_res.total else 1

    print(
        f"\n  {Color.CYAN}+-- [Batch Runner] -------------------------------------------+{Color.RESET}"
    )
    print(f"  |  Binary : {source_path.name:<48} |")
    print(
        f"  |  Cases  : {f'{len(cases)} testcases from {cases_dir.name}/{worker_label}':<48} |"
    )
    print(
        f"  |  Limits : {f'{limits.time_limit_ms}ms CPU, {limits.memory_limit_mb}MB RAM':<48} |"
    )
    print(f"  |  Engine : {runner.engine.disclosure_label:<48} |")
    print(
        f"  {Color.CYAN}+-------------------------------------------------------------+{Color.RESET}\n"
    )

    batch_res = (
        runner.evaluate_cases(
            source_path, cases, limits, mode=mode, checker=checker, workers=workers
        )
        if hasattr(runner, "evaluate_cases")
        else runner.run_batch(
            source_path, cases_dir, limits, mode=mode, checker=checker
        )
    )

    for res in batch_res.results:
        verdict_color = Color.GREEN if res.is_accepted else Color.RED
        badge = f"{verdict_color}[{res.verdict}]{Color.RESET}"
        print(
            f"  {badge:<34} {res.case_name:<16} {res.cpu_time_ms:>6.1f}ms  {res.peak_memory_mb:>5.1f}MB"
        )
        if not res.is_accepted and res.diff:
            for line in res.diff.splitlines():
                print(f"      {Color.YELLOW}{line}{Color.RESET}")

    is_all_passed = batch_res.passed == batch_res.total
    status_label = (
        f"{Color.GREEN}ALL PASSED{Color.RESET}"
        if is_all_passed
        else f"{Color.RED}FAILED{Color.RESET}"
    )
    print(
        f"\n  {Color.CYAN}============================================================={Color.RESET}"
    )
    print(
        f"  Summary: {batch_res.passed}/{batch_res.total} accepted ({status_label}) "
        f"* {batch_res.total_cpu_time_ms:.1f}ms * {batch_res.max_peak_memory_mb:.1f}MB"
    )
    print(
        f"  {Color.CYAN}============================================================={Color.RESET}\n"
    )
    return 0 if is_all_passed else 1


def fuzz_command(args: argparse.Namespace) -> int:
    resolved, resolve_err = _resolve_target_path(
        getattr(args, "binary", None), "fuzz", args
    )
    if resolved is None:
        err_msg = resolve_err or "No target file specified."
        if getattr(args, "json", False):
            engine = get_engine()
            payload = {
                "found_bug": False,
                "iterations_run": 0,
                "failing_input": None,
                "minimized_input": None,
                "oracle_output": None,
                "error_message": err_msg,
                "engine": engine.engine_name,
                "engine_precision": engine.precision_disclosure,
            }
            print(json.dumps(payload, indent=2))
        else:
            print(f"Error: {err_msg}", file=sys.stderr)
        return 1

    raw_path = resolved
    validation_err = _validate_source_file(raw_path)
    if validation_err:
        return _emit_cli_error("fuzz", validation_err, args)

    try:
        comp_res = CompilerManager.prepare(raw_path)
        target_exec = comp_res.executable_path
    except CompilationError as e:
        return _emit_cli_error("fuzz", e.message, args)

    oracle_path = _clean_path_input(args.oracle) if args.oracle else None
    if oracle_path is not None:
        val_err = _validate_source_file(oracle_path)
        if val_err:
            return _emit_cli_error("fuzz", f"Oracle error: {val_err}", args)
        try:
            oracle_comp = CompilerManager.prepare(oracle_path)
            oracle_path = oracle_comp.executable_path
        except CompilationError as e:
            return _emit_cli_error("fuzz", f"Error compiling oracle: {e.message}", args)

    workers = getattr(args, "workers", 1)
    iterations = getattr(args, "iterations", 50)
    should_minimize = getattr(args, "minimize", False)

    fuzz_mode_str = getattr(args, "mode", "token").lower()
    fuzz_epsilon = getattr(args, "epsilon", 1e-4)
    fuzz_checker: BaseChecker
    if fuzz_mode_str == "float":
        fuzz_checker = FloatToleranceChecker(epsilon=fuzz_epsilon)
    else:
        fuzz_mode_map = {
            "token": CheckerMode.TOKEN,
            "exact": CheckerMode.EXACT,
            "ignore_whitespace": CheckerMode.IGNORE_WHITESPACE,
        }
        fuzz_checker = OutputChecker(
            mode=fuzz_mode_map.get(fuzz_mode_str, CheckerMode.TOKEN)
        )

    fuzzer = Fuzzer(
        target_binary=target_exec,
        oracle=oracle_path,
        timeout_ms=args.time_limit,
        memory_limit_mb=args.memory_limit,
        checker=fuzz_checker,
    )

    if not getattr(args, "json", False):
        print(
            f"\n  {Color.CYAN}+-- [Concurrent Fuzzer] --------------------------------------+{Color.RESET}"
        )
        print(f"  |  Target     : {target_exec.name:<45} |")
        print(
            f"  |  Oracle     : {(oracle_path.name if oracle_path else 'Crash & limit check'):<45} |"
        )
        print(f"  |  Iterations : {iterations:<45} |")
        print(f"  |  Workers    : {workers:<45} |")
        print(f"  |  Engine     : {fuzzer.engine.disclosure_label:<45} |")
        print(
            f"  {Color.CYAN}+-------------------------------------------------------------+{Color.RESET}\n"
        )

    res = fuzzer.run(iterations=iterations, workers=workers)

    minimized_inp: str | None = None
    if res.found_bug and res.failing_input and should_minimize:
        minimizer = Minimizer(
            target_binary=target_exec,
            oracle=oracle_path,
            config=fuzzer.config,
        )
        minimized_inp = minimizer.minimize(res.failing_input)

    if getattr(args, "json", False):
        payload = {
            "found_bug": res.found_bug,
            "iterations_run": res.iterations_run,
            "failing_input": res.failing_input,
            "minimized_input": minimized_inp,
            "oracle_output": res.oracle_output,
            "error_message": res.error_message,
            "engine": fuzzer.engine.engine_name,
            "engine_precision": fuzzer.engine.precision_disclosure,
        }
        print(json.dumps(payload, indent=2))
        return 1 if res.found_bug else 0

    if res.found_bug:
        print(
            f"  {Color.RED}[BUG DISCOVERED]{Color.RESET} at iteration {res.iterations_run}!"
        )
        if res.error_message:
            print(f"  Error: {res.error_message}")
        if res.failing_input:
            failing_inp = res.failing_input
            if should_minimize and minimized_inp is not None:
                print(
                    f"\n  {Color.CYAN}[Minimizing]{Color.RESET} Delta-debugging failing input..."
                )
                print(f"  {Color.GREEN}[Minimization complete]{Color.RESET}")
                print(
                    f"\n{Color.YELLOW}[Minimal Reproducible Input]{Color.RESET}\n{minimized_inp.rstrip()}"
                )
            else:
                print(
                    f"\n{Color.YELLOW}[Failing Input]{Color.RESET}\n{failing_inp.rstrip()}"
                )
        return 1

    print(
        f"  {Color.GREEN}[PASS]{Color.RESET} All {iterations} randomized stress iterations completed successfully.\n"
    )
    return 0


def doctor_command(args: argparse.Namespace | None = None) -> int:
    """Diagnoses host environment and compiler availability."""
    engine = get_engine()
    engine_name = (
        "NativeEngine (Rust POSIX FFI)"
        if isinstance(engine, NativeEngine)
        else "SubprocessEngine (Universal Fallback)"
    )

    cpu_cores = os.cpu_count() or 1
    term_encoding = sys.stdout.encoding or "ascii"
    color_support = "ANSI Enabled" if Color.RESET != "" else "Disabled"
    compilers = CompilerManager.detect_compilers()
    cache_dir = CompilerManager.BUILD_DIR
    cache_count = len(list(cache_dir.glob("*.*"))) if cache_dir.is_dir() else 0
    update_tag = check_for_updates()
    path_diag = collect_path_diagnosis()

    if args is not None and getattr(args, "json", False):
        payload = {
            "version": VERSION,
            "platform": platform.system(),
            "release": platform.release(),
            "architecture": platform.machine(),
            "logical_cpus": cpu_cores,
            "terminal_encoding": term_encoding,
            "color_support": color_support == "ANSI Enabled",
            "active_engine": engine_name,
            "compilers": compilers,
            "build_cache_count": cache_count,
            "update_available": update_tag,
            "path_diagnostics": path_diag.to_dict(),
        }
        print(json.dumps(payload, indent=2))
        return 0

    print(
        f"\n  {Color.CYAN}+-- [System Doctor] ------------------------------------------+{Color.RESET}"
    )
    print(f"  |  Aestra Version : {Color.BOLD}v{VERSION:<41}{Color.RESET} |")
    print(f"  |  Platform       : {platform.system()} {platform.release():<37} |")
    print(f"  |  Architecture   : {platform.machine():<45} |")
    print(f"  |  Logical CPUs   : {f'{cpu_cores} threads available':<45} |")
    print(f"  |  Terminal I/O   : {f'{term_encoding} ({color_support})':<45} |")
    print(f"  |  Active Engine  : {engine_name:<45} |")

    if update_tag:
        print(
            _safe_console_text(
                f"  |  Update Alert  : {Color.YELLOW}★ New version available: v{VERSION} -> {update_tag}{Color.RESET}"
            )
        )

    print(
        f"  {Color.CYAN}+-------------------------------------------------------------+{Color.RESET}"
    )
    print("  | PATH & Installation Health:")
    path_badge_color = (
        Color.GREEN
        if path_diag.status == "PASS"
        else (Color.YELLOW if path_diag.status == "WARN" else Color.RED)
    )
    active_exe_label = path_diag.active_executable or "Not resolved on PATH"
    print(
        f"  |  - PATH Status : {path_badge_color}{path_diag.status}{Color.RESET} ({active_exe_label})"
    )
    for issue in path_diag.issues:
        sev_color = Color.RED if issue.severity == "FAIL" else Color.YELLOW
        print(f"  |    [{sev_color}{issue.severity}{Color.RESET}] {issue.summary}")
        print(f"  |           Why : {issue.why}")
        print(f"  |           Fix : {issue.recovery}")

    print(
        f"  {Color.CYAN}+-------------------------------------------------------------+{Color.RESET}"
    )
    print("  | Detected Toolchains & Compilers:")

    for name, path in compilers.items():
        if path:
            status = f"{Color.GREEN}Ready ({path}){Color.RESET}"
        else:
            status = f"{Color.GRAY}Not Found{Color.RESET}"
        print(f"  |  - {name:<10} : {status}")

    print(f"  |  Build Cache    : {cache_count} binaries in {cache_dir}")
    print(
        f"  {Color.CYAN}+-------------------------------------------------------------+{Color.RESET}\n"
    )
    return 0


def _find_windows_msi_product_code() -> str | None:
    """Looks up the installed Aestra MSI ProductCode GUID from the Windows registry."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None

    uninstall_roots = [
        (
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
    ]
    for hive, subkey_path in uninstall_roots:
        try:
            with winreg.OpenKey(hive, subkey_path) as root_key:
                count = winreg.QueryInfoKey(root_key)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(root_key, idx)
                        with winreg.OpenKey(root_key, name) as app_key:
                            display_name, _ = winreg.QueryValueEx(
                                app_key, "DisplayName"
                            )
                            if (
                                isinstance(display_name, str)
                                and display_name.strip().lower() == "aestra"
                                and name.startswith("{")
                                and name.endswith("}")
                            ):
                                return name
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def uninstall_command(_args: argparse.Namespace | None = None) -> int:
    """Launches the clean native uninstallation wizard for Aestra."""
    package_root = Path(__file__).resolve().parent.parent
    install_dir = (
        package_root if (package_root / "aestra.bat").exists() else Path(sys.prefix)
    )
    if not (install_dir / "aestra.bat").exists():
        fallback_dir = Path.home() / "AppData" / "Local" / "Programs" / "Aestra"
        if fallback_dir.exists():
            install_dir = fallback_dir

    print(
        _safe_console_text(
            f"\n  {Color.YELLOW}╭─ Aestra Uninstaller Wizard ───────────────────────────────────╮{Color.RESET}\n"
            f"  {Color.YELLOW}│{Color.RESET}  Cleanly removes Aestra binaries, PATH entries, and shortcuts {Color.YELLOW}│{Color.RESET}\n"
            f"  {Color.YELLOW}╰───────────────────────────────────────────────────────────────╯{Color.RESET}\n"
            f"  {Color.GRAY}Installation Footprint:{Color.RESET}\n"
            f"    • Program Location : {install_dir}\n"
            f"    • Local User Cache : {Path.home() / '.aestra'}\n"
            f"    • Environment      : User PATH & Desktop/Start Menu Shortcuts\n"
        )
    )

    try:
        confirm = (
            input(
                f"  {Color.RED}Are you sure you want to remove Aestra from this system? [y/N]:{Color.RESET} "
            )
            .strip()
            .lower()
        )
    except (KeyboardInterrupt, EOFError):
        print(f"\n  {Color.GRAY}Uninstallation cancelled.{Color.RESET}\n")
        return 0

    if confirm not in ("y", "yes"):
        print(f"  {Color.GRAY}Uninstallation cancelled.{Color.RESET}\n")
        return 0

    print(f"\n  {Color.CYAN}[*] Initiating system uninstallation...{Color.RESET}")

    if sys.platform == "win32":
        launched_msi = False
        product_code = _find_windows_msi_product_code()
        if product_code:
            try:
                print(
                    f"  {Color.CYAN}[*] Opening Windows Uninstallation Wizard ({product_code})...{Color.RESET}"
                )
                res = subprocess.run(
                    ["msiexec.exe", "/x", product_code],
                    check=False,
                )
                if res.returncode == 0:
                    launched_msi = True
            except (OSError, subprocess.SubprocessError):
                pass

        if not launched_msi:
            try:
                subprocess.run(
                    ["cmd.exe", "/c", "start", "ms-settings:appsfeatures"], check=False
                )
                print(
                    f"  {Color.GREEN}[*] Opened Windows Installed Apps. Select 'Aestra' -> 'Uninstall'.{Color.RESET}"
                )
            except (OSError, subprocess.SubprocessError):
                pass

    local_aestra = Path.home() / ".aestra"
    if local_aestra.exists():
        shutil.rmtree(local_aestra, ignore_errors=True)
        print(
            f"  {Color.GREEN}[OK]{Color.RESET} Cleaned local user directory: {local_aestra}"
        )

    print(
        f"\n  {Color.GREEN}[Complete]{Color.RESET} Uninstallation routine finished. Thank you for using Aestra!\n"
    )
    return 0


def _interactive_resolve_source(prompt_text: str) -> Path | None:
    """Prompts for a source file in the interactive shell with empty-input auto-discovery."""
    raw_path = input(prompt_text).strip()
    if not raw_path:
        candidates = find_candidate_sources(preferred_lang=get_preferred_language())
        if len(candidates) == 1:
            chosen = candidates[0]
            print(f"  {Color.CYAN}[Auto-detected]{Color.RESET} Using '{chosen.name}'")
            return chosen
        if len(candidates) > 1:
            print(f"  {Color.CYAN}Multiple source files found:{Color.RESET}")
            for idx, cand in enumerate(candidates, start=1):
                print(f"    [{idx}] {cand.name}")
            pick = input("  Choose number or enter file path: ").strip()
            if pick.isdigit() and 1 <= int(pick) <= len(candidates):
                return candidates[int(pick) - 1]
            if pick:
                path = _clean_path_input(pick)
                val_err = _validate_source_file(path)
                if val_err:
                    print(f"  {Color.RED}[Error]{Color.RESET} {val_err}\n")
                    return None
                return path
            print(f"  {Color.YELLOW}[Cancelled]{Color.RESET} No file selected.\n")
            return None

        print(
            f"  {Color.YELLOW}[Missing Path]{Color.RESET} No file path entered and no "
            "solution files (.cpp, .py, .c, .rs, .go) found in this folder."
        )
        create_now = (
            input("  Create a solution right here in terminal? [y/N]: ").strip().lower()
        )
        if create_now in ("y", "yes"):
            new_command(argparse.Namespace(json=False))
            refreshed = find_candidate_sources(preferred_lang=get_preferred_language())
            if len(refreshed) == 1:
                return refreshed[0]
        print()
        return None

    path = _clean_path_input(raw_path)
    validation_err = _validate_source_file(path)
    if validation_err:
        print(f"  {Color.RED}[Error]{Color.RESET} {validation_err}\n")
        return None
    return path


def interactive_shell() -> int:
    """Launches an interactive console window for Aestra."""
    print(_safe_console_text(SHELL_HEADER))
    if not is_aestra_discoverable_on_path():
        print(
            f"  {Color.YELLOW}[PATH Tip]{Color.RESET} 'aestra' was not detected on your system PATH. "
            "Run 'doctor' for exact setup commands.\n"
        )
    update_tag = check_for_updates()
    if update_tag:
        print(
            _safe_console_text(
                f"  {Color.YELLOW}╭───────────────────────────────────────────────────────────────╮\n"
                f"  │  {Color.BOLD}★ UPDATE AVAILABLE:{Color.RESET} {Color.YELLOW}v{VERSION} -> {update_tag:<32}{Color.YELLOW}│\n"
                f"  │  Run 'winget upgrade Aestra' or download from:              │\n"
                f"  │  https://github.com/Elitsuv/aestra/releases                │\n"
                f"  ╰───────────────────────────────────────────────────────────────╯{Color.RESET}\n"
            )
        )
    engine = get_engine()
    engine_name = (
        "NativeEngine (POSIX kernel)"
        if isinstance(engine, NativeEngine)
        else "SubprocessEngine (Universal Fallback)"
    )
    host_info = f"{platform.system()} {platform.machine()} ({platform.python_implementation()} {platform.python_version()})"
    pref_lang = get_preferred_language()
    pref_label = (
        SUPPORTED_LANGUAGES[pref_lang].display_name
        if pref_lang in SUPPORTED_LANGUAGES
        else "Not set (select [8] or run 'lang')"
    )
    print(
        _safe_console_text(
            f"  {Color.CYAN}╭─ System Environment ──────────────────────────────────────────╮{Color.RESET}\n"
            f"  {Color.CYAN}│{Color.RESET}  Active Sandbox : {Color.GREEN}{engine_name:<46}{Color.RESET}{Color.CYAN}│{Color.RESET}\n"
            f"  {Color.CYAN}│{Color.RESET}  Host Platform  : {host_info:<46}{Color.CYAN}│{Color.RESET}\n"
            f"  {Color.CYAN}│{Color.RESET}  Default Lang   : {pref_label:<46}{Color.CYAN}│{Color.RESET}\n"
            f"  {Color.CYAN}╰───────────────────────────────────────────────────────────────╯{Color.RESET}\n"
        )
    )

    menu = _safe_console_text(
        f"  {Color.CYAN}╭─ Quick Actions ───────────────────────────────────────────────╮{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[1]{Color.RESET} {Color.BOLD}Run Solution{Color.RESET}     Benchmark source or binary (.cpp, .py)    {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[2]{Color.RESET} {Color.BOLD}Batch Test{Color.RESET}       Test solution against cases/ directory    {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[3]{Color.RESET} {Color.BOLD}Stress & Fuzz{Color.RESET}    Auto-fuzz edge cases with DDmin minimizer {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[4]{Color.RESET} {Color.BOLD}System Doctor{Color.RESET}    Inspect compilers, PATH & toolchain health{Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[5]{Color.RESET} {Color.BOLD}Clean Cache{Color.RESET}      Wipe cached binaries (.aestra/build)      {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[6]{Color.RESET} {Color.BOLD}Uninstall{Color.RESET}        Launch native uninstallation wizard       {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[7]{Color.RESET} {Color.BOLD}New / Paste Code{Color.RESET} Pick language, add code & cases in shell  {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.CYAN}[8]{Color.RESET} {Color.BOLD}Set Language{Color.RESET}     Configure default coding language         {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}│{Color.RESET}  {Color.GRAY}[0] Exit{Color.RESET}                                                       {Color.CYAN}│{Color.RESET}\n"
        f"  {Color.CYAN}╰───────────────────────────────────────────────────────────────╯{Color.RESET}\n"
        f"  {Color.YELLOW}✦ Quick Start:{Color.RESET} {Color.GRAY}Type a number {Color.RESET}(0-8){Color.GRAY} or a command {Color.RESET}(new, lang, run, test, doctor){Color.GRAY}.{Color.RESET}\n"
    )

    prompt_sym = (
        "❯"
        if sys.platform != "win32" or "utf" in (sys.stdout.encoding or "").lower()
        else ">"
    )

    while True:
        try:
            print(menu)
            choice = input(
                f"  {Color.CYAN}{Color.BOLD}aestra {prompt_sym}{Color.RESET} "
            ).strip()
            if not choice:
                continue

            if choice in ("0", "exit", "quit", "q"):
                print(f"\n  {Color.GREEN}Exiting Aestra. Happy coding!{Color.RESET}\n")
                return 0

            elif choice in ("1", "run"):
                path = _interactive_resolve_source(
                    "  Enter target file (press Enter to auto-detect): "
                )
                if path is None:
                    continue

                inp_data = input("  Standard input (press Enter for none): ")
                t_str = input("  Time limit ms [default: 2000]: ").strip()
                m_str = input("  Memory limit MB [default: 512]: ").strip()

                time_limit = int(t_str) if t_str.isdigit() else 2000
                mem_limit = int(m_str) if m_str.isdigit() else 512

                ns = argparse.Namespace(
                    binary=str(path),
                    input=inp_data,
                    time_limit=time_limit,
                    memory_limit=mem_limit,
                )
                run_command(ns)
                print()

            elif choice in ("2", "test"):
                path = _interactive_resolve_source(
                    "  Enter target file (press Enter to auto-detect): "
                )
                if path is None:
                    continue

                raw_cases = input(
                    "  Enter testcases directory (press Enter to auto-discover): "
                ).strip()
                if raw_cases:
                    cases_dir = _clean_path_input(raw_cases)
                else:
                    discovered = _discover_default_cases_dir(path)
                    if discovered is None:
                        print(
                            f"  {Color.RED}[Error]{Color.RESET} No cases directory entered and none of "
                            "('cases/', 'testcases/', 'tests/') were found.\n"
                        )
                        continue
                    cases_dir = discovered
                    print(
                        f"  {Color.CYAN}[Auto-detected]{Color.RESET} Using cases directory '{cases_dir}'"
                    )

                if not cases_dir.is_dir():
                    print(
                        f"  {Color.RED}[Error]{Color.RESET} Directory '{cases_dir}' does not exist.\n"
                    )
                    continue

                mode_str = (
                    input(
                        "  Checker mode [token / exact / ignore_whitespace] (default: token): "
                    )
                    .strip()
                    .lower()
                    or "token"
                )
                t_str = input("  Time limit ms [default: 2000]: ").strip()
                m_str = input("  Memory limit MB [default: 512]: ").strip()
                w_str = input("  Concurrency workers [default: 1]: ").strip()

                time_limit = int(t_str) if t_str.isdigit() else 2000
                mem_limit = int(m_str) if m_str.isdigit() else 512
                workers = int(w_str) if w_str.isdigit() and int(w_str) > 0 else 1

                ns = argparse.Namespace(
                    binary=str(path),
                    cases=str(cases_dir),
                    mode=mode_str,
                    time_limit=time_limit,
                    memory_limit=mem_limit,
                    workers=workers,
                )
                test_command(ns)
                print()

            elif choice in ("3", "fuzz"):
                path = _interactive_resolve_source(
                    "  Enter target file to fuzz (press Enter to auto-detect): "
                )
                if path is None:
                    continue

                iter_str = input("  Number of iterations [default: 50]: ").strip()
                iterations = int(iter_str) if iter_str.isdigit() else 50
                oracle_str = input(
                    "  Oracle file (press Enter for crash-only): "
                ).strip()
                oracle_val = oracle_str if oracle_str else None

                ns = argparse.Namespace(
                    binary=str(path),
                    oracle=oracle_val,
                    iterations=iterations,
                    workers=4,
                    minimize=True,
                    time_limit=2000,
                    memory_limit=512,
                )
                fuzz_command(ns)
                print()

            elif choice in ("4", "doctor"):
                doctor_command()

            elif choice in ("5", "clean"):
                cleaned = CompilerManager.clean_cache()
                print(
                    f"  {Color.GREEN}[Cache Cleaned]{Color.RESET} Removed {cleaned} binary artifacts from .aestra/build.\n"
                )

            elif choice in ("6", "uninstall"):
                uninstall_command()

            elif choice in ("7", "new", "init"):
                exit_c, created_path = _execute_new_workflow(
                    argparse.Namespace(json=False)
                )
                if exit_c == 0 and created_path is not None:
                    next_act = input(
                        "  Run now? [1] Batch Test  [2] Run with stdin  [Enter] Menu: "
                    ).strip()
                    if next_act == "1":
                        test_command(
                            argparse.Namespace(
                                binary=str(created_path),
                                cases=None,
                                mode="token",
                                time_limit=2000,
                                memory_limit=512,
                                workers=1,
                            )
                        )
                    elif next_act == "2":
                        stdin_val = input("  Standard input (press Enter for none): ")
                        run_command(
                            argparse.Namespace(
                                binary=str(created_path),
                                input=stdin_val,
                                time_limit=2000,
                                memory_limit=512,
                            )
                        )

            elif choice in ("8", "lang"):
                picked_lang = _prompt_language_choice(get_preferred_language())
                lang_command(argparse.Namespace(language=picked_lang, json=False))

            else:
                parts = choice.split()
                cmd = parts[0].lower()
                if cmd == "doctor":
                    doctor_command()
                elif cmd == "lang":
                    lang_command(
                        argparse.Namespace(
                            language=parts[1] if len(parts) > 1 else None,
                            json=False,
                        )
                    )
                elif cmd in ("new", "init"):
                    new_command(
                        argparse.Namespace(
                            lang=parts[1] if len(parts) > 1 else None,
                            json=False,
                        )
                    )
                elif cmd == "run":
                    ns = argparse.Namespace(
                        binary=parts[1] if len(parts) > 1 else None,
                        input="",
                        time_limit=2000,
                        memory_limit=512,
                    )
                    run_command(ns)
                elif cmd == "test":
                    ns = argparse.Namespace(
                        binary=parts[1] if len(parts) > 1 else None,
                        cases=parts[2] if len(parts) > 2 else None,
                        mode="token",
                        time_limit=2000,
                        memory_limit=512,
                        workers=1,
                    )
                    test_command(ns)
                else:
                    print(
                        f"  {Color.YELLOW}[Unknown command]{Color.RESET} '{choice}'. Enter 0-8 to select an option.\n"
                    )

        except (KeyboardInterrupt, EOFError):
            print(f"\n  {Color.GRAY}Session closed.{Color.RESET}")
            return 0
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]

    has_no_color = "--no-color" in argv or os.environ.get("NO_COLOR") is not None
    if has_no_color:
        Color.disable()
    else:
        Color.enable()
        _enable_windows_ansi()

    filtered_for_shell = [a for a in argv if a != "--no-color"]
    if not filtered_for_shell:
        return interactive_shell()

    color_parser = argparse.ArgumentParser(add_help=False)
    color_parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color formatting in console output",
    )

    parser = argparse.ArgumentParser(
        prog="aestra",
        description=f"Aestra v{VERSION} - Deterministic execution sandbox for competitive programming",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[color_parser],
        epilog="""Examples:
  aestra                                  Launch interactive shell
  aestra new --lang cpp                   Create solution + paste code & cases in terminal
  aestra lang cpp                         Set default language for quickstart
  aestra doctor                           Inspect toolchains & environment health
  aestra run ./solution.cpp               Run with microsecond telemetry
  aestra test                             Auto-detect solution & cases/ and run tests
  aestra fuzz ./solution.py --iterations 100 --workers 4
""",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    new_parser = subparsers.add_parser(
        "new",
        aliases=["init"],
        help="Pick language, add/paste solution code & sample cases right in the terminal",
        parents=[color_parser],
    )
    new_parser.add_argument(
        "--lang",
        type=str,
        default=None,
        help="Target language (cpp, py, c, rs, go)",
    )
    new_parser.add_argument(
        "--file",
        type=str,
        default=None,
        help="Target filename (default: solution.<ext>)",
    )
    new_parser.add_argument(
        "--code",
        type=str,
        default=None,
        help="Inline source code to write directly without opening an editor",
    )
    new_parser.add_argument(
        "--paste",
        action="store_true",
        help="Paste or type multi-line source code directly in the terminal",
    )
    new_parser.add_argument(
        "--template",
        action="store_true",
        help="Write the starter boilerplate template without prompting for code",
    )
    new_parser.add_argument(
        "--sample-in",
        type=str,
        default=None,
        help="Optional sample input string to save as cases/01.in",
    )
    new_parser.add_argument(
        "--sample-out",
        type=str,
        default=None,
        help="Optional expected output string to save as cases/01.out",
    )
    new_parser.add_argument(
        "--no-cases",
        action="store_true",
        help="Skip sample testcase prompt",
    )
    new_parser.add_argument(
        "--set-default",
        action="store_true",
        help="Save the selected language as your default preference",
    )
    new_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite target file if it already exists",
    )
    new_parser.add_argument(
        "--test",
        action="store_true",
        help="Immediately run batch tests after creating the file",
    )
    new_parser.add_argument(
        "--run",
        action="store_true",
        help="Immediately run the newly created file",
    )
    new_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON payload to stdout",
    )

    lang_parser = subparsers.add_parser(
        "lang",
        help="View or set your default competitive programming language",
        parents=[color_parser],
    )
    lang_parser.add_argument(
        "language",
        nargs="?",
        default=None,
        help="Language to set as default (cpp, py, c, rs, go)",
    )
    lang_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON payload to stdout",
    )

    run_parser = subparsers.add_parser(
        "run",
        help="Run a binary or source file under hardware resource limits",
        parents=[color_parser],
    )
    run_parser.add_argument(
        "binary",
        nargs="?",
        default=None,
        help="Path to executable binary or source file (auto-detected if omitted)",
    )
    run_parser.add_argument(
        "--time-limit",
        type=int,
        default=2000,
        help="CPU time limit in ms (default: 2000)",
    )
    run_parser.add_argument(
        "--memory-limit",
        type=int,
        default=512,
        help="Memory limit in MB (default: 512)",
    )
    run_parser.add_argument(
        "--input", type=str, default=None, help="Input string to pass via stdin"
    )
    run_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON telemetry payload to stdout",
    )

    test_parser = subparsers.add_parser(
        "test",
        help="Run batch test cases against a binary or source file",
        parents=[color_parser],
    )
    test_parser.add_argument(
        "binary",
        nargs="?",
        default=None,
        help="Path to executable binary or source file (auto-detected if omitted)",
    )
    test_parser.add_argument(
        "--cases",
        required=False,
        default=None,
        help="Directory containing test cases (*.in with *.out/*.ans). Auto-discovered if omitted.",
    )
    test_parser.add_argument(
        "--mode",
        choices=["token", "exact", "ignore_whitespace", "float"],
        default="token",
        help="Output comparison mode: token, exact, ignore_whitespace, or float (default: token)",
    )
    test_parser.add_argument(
        "--epsilon",
        type=float,
        default=1e-4,
        help="Tolerance for floating-point comparisons when --mode float is used (default: 1e-4)",
    )
    test_parser.add_argument(
        "--time-limit",
        type=int,
        default=2000,
        help="CPU time limit in ms (default: 2000)",
    )
    test_parser.add_argument(
        "--memory-limit",
        type=int,
        default=512,
        help="Memory limit in MB (default: 512)",
    )
    test_parser.add_argument(
        "-w",
        "--workers",
        type=int,
        default=1,
        help="Number of concurrent test worker threads (default: 1)",
    )
    test_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON batch evaluation report to stdout",
    )

    fuzz_parser = subparsers.add_parser(
        "fuzz",
        help="Run automated concurrent fuzzing against edge cases",
        parents=[color_parser],
    )
    fuzz_parser.add_argument(
        "binary",
        nargs="?",
        default=None,
        help="Path to target binary or source file (auto-detected if omitted)",
    )
    fuzz_parser.add_argument(
        "--oracle",
        type=str,
        default=None,
        help="Path to trusted oracle binary or script for differential checking",
    )
    fuzz_parser.add_argument(
        "--iterations",
        type=int,
        default=50,
        help="Number of randomized fuzzing iterations (default: 50)",
    )
    fuzz_parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Number of concurrent fuzzing worker threads (default: 4)",
    )
    fuzz_parser.add_argument(
        "--minimize",
        action="store_true",
        help="Automatically delta-debug minimize failing testcase if a bug is found",
    )
    fuzz_parser.add_argument(
        "--mode",
        choices=["token", "exact", "ignore_whitespace", "float"],
        default="token",
        help="Output comparison mode against oracle: token, exact, ignore_whitespace, or float (default: token)",
    )
    fuzz_parser.add_argument(
        "--epsilon",
        type=float,
        default=1e-4,
        help="Tolerance for floating-point comparisons when --mode float is used (default: 1e-4)",
    )
    fuzz_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON fuzzing report to stdout",
    )
    fuzz_parser.add_argument(
        "--time-limit",
        type=int,
        default=2000,
        help="CPU time limit in ms (default: 2000)",
    )
    fuzz_parser.add_argument(
        "--memory-limit",
        type=int,
        default=512,
        help="Memory limit in MB (default: 512)",
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Inspect compiler toolchains and sandbox health",
        parents=[color_parser],
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON environment telemetry to stdout",
    )

    subparsers.add_parser(
        "uninstall",
        help="Launch native uninstaller wizard",
        parents=[color_parser],
    )

    subparsers.add_parser(
        "interactive",
        help="Open the interactive terminal dashboard",
        parents=[color_parser],
    )

    app_parser = subparsers.add_parser(
        "app",
        aliases=["gui"],
        help="Launch the offline glassmorphic Aestra Studio desktop app",
        parents=[color_parser],
    )
    app_parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Local loopback port (default: ephemeral port)",
    )
    app_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start local loopback server without opening a window",
    )
    app_parser.add_argument(
        "--detached",
        action="store_true",
        help="Launch detached without a console window (Windows)",
    )
    app_parser.add_argument(
        "--create-shortcut",
        action="store_true",
        help="Create Desktop and Start Menu shortcuts for Aestra Studio",
    )

    args = parser.parse_args(argv)
    if getattr(args, "no_color", False):
        Color.disable()

    if args.command in ("new", "init"):
        return new_command(args)
    elif args.command == "lang":
        return lang_command(args)
    elif args.command == "run":
        return run_command(args)
    elif args.command == "test":
        return test_command(args)
    elif args.command == "fuzz":
        return fuzz_command(args)
    elif args.command == "doctor":
        return doctor_command(args)
    elif args.command == "uninstall":
        return uninstall_command(args)
    elif args.command == "interactive":
        return interactive_shell()
    elif args.command in ("app", "gui"):
        from src.app import app_command

        return app_command(args)
    else:
        print(_safe_console_text(BANNER))
        parser.print_help()
        return 0


if __name__ == "__main__":
    sys.exit(main())
