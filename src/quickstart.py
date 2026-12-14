from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from src.compiler import CompilerManager


@dataclass(frozen=True, slots=True)
class LanguageSpec:
    """Configuration and starter template metadata for a supported language."""

    key: str
    display_name: str
    extension: str
    compiler_key: str
    aliases: tuple[str, ...]
    template: str


SUPPORTED_LANGUAGES: dict[str, LanguageSpec] = {
    "cpp": LanguageSpec(
        key="cpp",
        display_name="C++ (C++20)",
        extension=".cpp",
        compiler_key="C++",
        aliases=("cpp", "c++", "cc", "cxx", ".cpp", ".cc", ".cxx"),
        template=(
            "#include <iostream>\n"
            "\n"
            "int main() {\n"
            "    std::ios::sync_with_stdio(false);\n"
            "    std::cin.tie(nullptr);\n"
            "\n"
            "    long long a, b;\n"
            "    if (std::cin >> a >> b) {\n"
            "        std::cout << (a + b) << '\\n';\n"
            "    }\n"
            "    return 0;\n"
            "}\n"
        ),
    ),
    "py": LanguageSpec(
        key="py",
        display_name="Python",
        extension=".py",
        compiler_key="Python",
        aliases=("py", "python", "python3", ".py"),
        template=(
            "import sys\n"
            "\n"
            "\n"
            "def solve() -> None:\n"
            "    tokens = sys.stdin.read().split()\n"
            "    if len(tokens) >= 2:\n"
            "        print(int(tokens[0]) + int(tokens[1]))\n"
            "    elif tokens:\n"
            "        print(tokens[0])\n"
            "\n"
            "\n"
            'if __name__ == "__main__":\n'
            "    solve()\n"
        ),
    ),
    "c": LanguageSpec(
        key="c",
        display_name="C",
        extension=".c",
        compiler_key="C",
        aliases=("c", ".c"),
        template=(
            "#include <stdio.h>\n"
            "\n"
            "int main(void) {\n"
            "    long long a = 0, b = 0;\n"
            '    if (scanf("%lld %lld", &a, &b) == 2) {\n'
            '        printf("%lld\\n", a + b);\n'
            "    }\n"
            "    return 0;\n"
            "}\n"
        ),
    ),
    "rs": LanguageSpec(
        key="rs",
        display_name="Rust",
        extension=".rs",
        compiler_key="Rust",
        aliases=("rs", "rust", ".rs"),
        template=(
            "use std::io::{self, Read};\n"
            "\n"
            "fn main() {\n"
            "    let mut input = String::new();\n"
            "    let _ = io::stdin().read_to_string(&mut input);\n"
            "    let nums: Vec<i64> = input\n"
            "        .split_whitespace()\n"
            "        .filter_map(|t| t.parse::<i64>().ok())\n"
            "        .collect();\n"
            "    if nums.len() >= 2 {\n"
            '        println!("{}", nums[0] + nums[1]);\n'
            "    }\n"
            "}\n"
        ),
    ),
    "go": LanguageSpec(
        key="go",
        display_name="Go",
        extension=".go",
        compiler_key="Go",
        aliases=("go", "golang", ".go"),
        template=(
            "package main\n"
            "\n"
            'import "fmt"\n'
            "\n"
            "func main() {\n"
            "    var a, b int64\n"
            "    if _, err := fmt.Scan(&a, &b); err == nil {\n"
            "        fmt.Println(a + b)\n"
            "    }\n"
            "}\n"
        ),
    ),
}

_ALIAS_TO_KEY: dict[str, str] = {
    alias: spec.key for spec in SUPPORTED_LANGUAGES.values() for alias in spec.aliases
}

_SOURCE_EXTENSIONS: frozenset[str] = frozenset(
    {".cpp", ".cc", ".cxx", ".c", ".py", ".rs", ".go"}
)


def normalize_language(raw: str | None) -> str | None:
    """Resolves user input or file extension alias into a canonical language key."""
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if cleaned in SUPPORTED_LANGUAGES:
        return cleaned
    return _ALIAS_TO_KEY.get(cleaned)


def _prefs_file_path(prefs_dir: Path | None = None) -> Path:
    if prefs_dir is not None:
        return prefs_dir / "prefs.json"
    env_home = os.environ.get("AESTRA_HOME")
    if env_home:
        return Path(env_home) / "prefs.json"
    local_dir = Path.cwd() / ".aestra"
    if local_dir.is_dir() or (local_dir / "prefs.json").is_file():
        return local_dir / "prefs.json"
    return Path.home() / ".aestra" / "prefs.json"


def get_preferred_language(prefs_dir: Path | None = None) -> str | None:
    """Reads the saved default language preference from local or user config."""
    candidates: list[Path]
    if prefs_dir is not None:
        candidates = [prefs_dir / "prefs.json"]
    elif os.environ.get("AESTRA_HOME"):
        candidates = [Path(os.environ["AESTRA_HOME"]) / "prefs.json"]
    else:
        candidates = [
            Path.cwd() / ".aestra" / "prefs.json",
            Path.home() / ".aestra" / "prefs.json",
        ]

    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                lang = normalize_language(
                    str(data.get("default_language", ""))
                    if data.get("default_language") is not None
                    else None
                )
                if lang is not None:
                    return lang
        except (OSError, ValueError, TypeError):
            continue
    return None


def set_preferred_language(lang: str, prefs_dir: Path | None = None) -> str:
    """Validates and persists the default programming language preference."""
    canonical = normalize_language(lang)
    if canonical is None:
        supported = ", ".join(SUPPORTED_LANGUAGES.keys())
        raise ValueError(f"Unsupported language '{lang}'. Choose one of: {supported}")

    target = _prefs_file_path(prefs_dir)
    data: dict[str, object] = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data = existing
        except (OSError, ValueError, TypeError):
            data = {}

    data["default_language"] = canonical
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return canonical


def read_multiline_terminal_input(
    prompt_header: str,
    *,
    sentinel: str = "END",
    input_fn: Callable[[str], str] | None = None,
) -> str:
    """Reads multi-line code or testcase text in the terminal until sentinel or EOF."""
    reader = input_fn if input_fn is not None else input
    print(prompt_header)
    lines: list[str] = []
    while True:
        try:
            line = reader("")
        except EOFError:
            break
        if line.strip() == sentinel:
            break
        lines.append(line)

    text = "\n".join(lines)
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def find_candidate_sources(
    directory: Path | None = None, preferred_lang: str | None = None
) -> list[Path]:
    """Discovers likely solution source files in a directory, ranked by convention."""
    search_dir = directory if directory is not None else Path.cwd()
    if not search_dir.is_dir():
        return []

    pref_ext = (
        SUPPORTED_LANGUAGES[preferred_lang].extension
        if preferred_lang in SUPPORTED_LANGUAGES
        else None
    )

    files = [
        p
        for p in search_dir.iterdir()
        if p.is_file() and p.suffix.lower() in _SOURCE_EXTENSIONS
    ]

    def sort_key(p: Path) -> tuple[int, int, str]:
        stem_lower = p.stem.lower()
        name_rank = (
            0 if stem_lower == "solution" else (1 if stem_lower == "main" else 2)
        )
        ext_rank = 0 if (pref_ext is not None and p.suffix.lower() == pref_ext) else 1
        return (name_rank, ext_rank, p.name.lower())

    return sorted(files, key=sort_key)


def is_aestra_discoverable_on_path() -> bool:
    """Checks whether `aestra` resolves via PATH entries (ignoring CWD .bat lookup)."""
    raw_path = os.environ.get("PATH", "")
    if not raw_path:
        return False

    path_entries = [
        part.strip().strip('"').strip()
        for part in raw_path.split(os.pathsep)
        if part.strip()
    ]
    names = (
        ("aestra.exe", "aestra.bat", "aestra.cmd", "aestra")
        if sys.platform == "win32"
        else ("aestra",)
    )
    for entry in path_entries:
        folder = Path(os.path.expandvars(entry))
        if not folder.is_dir():
            continue
        if any((folder / name).is_file() for name in names):
            return True

    which_hit = shutil.which("aestra")
    if which_hit:
        parent = str(Path(which_hit).parent).rstrip("\\/").lower()
        return any(
            os.path.expandvars(e).rstrip("\\/").lower() == parent for e in path_entries
        )
    return False


def create_solution_workspace(
    *,
    language: str,
    target_dir: Path | None = None,
    filename: str | None = None,
    code: str | None = None,
    sample_input: str | None = None,
    sample_expected: str | None = None,
    overwrite: bool = False,
) -> tuple[Path, Path | None, bool]:
    """Writes a solution file and optional starter sample testcase into target_dir."""
    canonical = normalize_language(language)
    if canonical is None:
        supported = ", ".join(SUPPORTED_LANGUAGES.keys())
        raise ValueError(
            f"Unsupported language '{language}'. Choose one of: {supported}"
        )

    spec = SUPPORTED_LANGUAGES[canonical]
    base_dir = target_dir if target_dir is not None else Path.cwd()
    base_dir.mkdir(parents=True, exist_ok=True)

    target_name = (
        filename.strip()
        if filename and filename.strip()
        else f"solution{spec.extension}"
    )
    sol_path = Path(target_name)
    if not sol_path.is_absolute():
        sol_path = base_dir / sol_path
    if sol_path.suffix == "":
        sol_path = sol_path.with_suffix(spec.extension)

    if sol_path.exists() and not overwrite:
        raise FileExistsError(
            f"File '{sol_path}' already exists. Pass --force to overwrite."
        )

    final_code = code if (code is not None and code.strip()) else spec.template
    if not final_code.endswith("\n"):
        final_code += "\n"
    sol_path.parent.mkdir(parents=True, exist_ok=True)
    sol_path.write_text(final_code, encoding="utf-8")

    created_case = False
    cases_dir: Path | None = None
    if sample_input is not None and sample_expected is not None:
        cases_dir = sol_path.parent / "cases"
        cases_dir.mkdir(parents=True, exist_ok=True)
        idx = 1
        while (cases_dir / f"{idx:02d}.in").exists():
            idx += 1
        in_val = sample_input if sample_input.endswith("\n") else f"{sample_input}\n"
        out_val = (
            sample_expected
            if sample_expected.endswith("\n")
            else f"{sample_expected}\n"
        )
        (cases_dir / f"{idx:02d}.in").write_text(in_val, encoding="utf-8")
        (cases_dir / f"{idx:02d}.out").write_text(out_val, encoding="utf-8")
        created_case = True

    return sol_path, cases_dir, created_case


def check_language_compiler_ready(language: str) -> tuple[bool, str | None]:
    """Checks whether the toolchain for the selected language is ready on PATH."""
    canonical = normalize_language(language)
    if canonical is None:
        return False, None
    spec = SUPPORTED_LANGUAGES[canonical]
    compilers = CompilerManager.detect_compilers()
    path = compilers.get(spec.compiler_key)
    return (path is not None, path)
