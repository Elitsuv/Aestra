from __future__ import annotations

import os
import shutil
import site
import sys
import sysconfig
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class PathIssue:
    """Represents a single PATH or installation shadowing problem."""

    code: str
    severity: str  # "FAIL" | "WARN"
    summary: str
    why: str
    recovery: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "summary": self.summary,
            "why": self.why,
            "recovery": self.recovery,
        }


@dataclass(frozen=True, slots=True)
class PathDiagnosisReport:
    """Structured result of PATH and executable resolution diagnostics."""

    status: str  # "PASS" | "WARN" | "FAIL"
    active_executable: str | None
    all_executables: list[str]
    scripts_dir: str
    user_scripts_dir: str | None
    restart_required: bool
    issues: list[PathIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "active_executable": self.active_executable,
            "all_executables": list(self.all_executables),
            "scripts_dir": self.scripts_dir,
            "user_scripts_dir": self.user_scripts_dir,
            "restart_required": self.restart_required,
            "issues": [issue.to_dict() for issue in self.issues],
        }


def split_path_entries(raw_path: str | None, pathsep: str | None = None) -> list[str]:
    """Splits a PATH string into clean non-empty directory entries."""
    if not raw_path:
        return []
    sep = pathsep if pathsep is not None else os.pathsep
    entries: list[str] = []
    for part in raw_path.split(sep):
        cleaned = part.strip().strip('"').strip()
        if cleaned:
            entries.append(cleaned)
    return entries


def normalize_path_entry(entry: str, platform_name: str | None = None) -> str:
    """Normalizes a directory entry for reliable cross-platform comparison."""
    plat = platform_name if platform_name is not None else sys.platform
    expanded = os.path.expandvars(os.path.expanduser(entry.strip().strip('"')))
    # Strip trailing separators except root paths like C:\ or /
    if (
        len(expanded) > 1
        and expanded.endswith(("/", "\\"))
        and not (len(expanded) == 3 and expanded[1] == ":")
    ):
        expanded = expanded.rstrip("/\\")
    if plat == "win32":
        return expanded.replace("/", "\\").lower()
    return expanded


def _contains_path(
    entries: list[str], target_dir: str, platform_name: str | None = None
) -> bool:
    norm_target = normalize_path_entry(target_dir, platform_name)
    return any(normalize_path_entry(e, platform_name) == norm_target for e in entries)


def _format_add_to_path_hint(directory: str, platform_name: str | None = None) -> str:
    plat = platform_name if platform_name is not None else sys.platform
    if plat == "win32":
        return (
            "PowerShell (User PATH): "
            f'[Environment]::SetEnvironmentVariable("Path", $env:Path + ";{directory}", "User") '
            "then open a new terminal."
        )
    return (
        f'Add `export PATH="{directory}:$PATH"` to your shell profile '
        "(~/.bashrc or ~/.zshrc) and restart your shell."
    )


def analyze_path_state(
    process_path: str | None,
    scripts_dir: str,
    *,
    user_scripts_dir: str | None = None,
    registry_user_path: str | None = None,
    registry_machine_path: str | None = None,
    discovered_executables: list[str] | None = None,
    existing_dirs: set[str] | None = None,
    aestra_in_scripts: bool = False,
    aestra_in_user_scripts: bool = False,
    platform_name: str | None = None,
    pathsep: str | None = None,
) -> PathDiagnosisReport:
    """Pure diagnostic analyzer for PATH resolution, shadowing, and stale entries."""
    plat = platform_name if platform_name is not None else sys.platform
    proc_entries = split_path_entries(process_path, pathsep=pathsep)
    user_entries = split_path_entries(registry_user_path, pathsep=pathsep)
    machine_entries = split_path_entries(registry_machine_path, pathsep=pathsep)
    registry_entries = user_entries + machine_entries

    execs = list(discovered_executables) if discovered_executables is not None else []
    active_exe = execs[0] if execs else None
    issues: list[PathIssue] = []
    restart_required = False

    def dir_exists(raw: str) -> bool:
        if existing_dirs is not None:
            return normalize_path_entry(raw, plat) in {
                normalize_path_entry(d, plat) for d in existing_dirs
            }
        return Path(os.path.expandvars(raw)).is_dir()

    # 1. Check whether process PATH is stale relative to Windows registry PATH
    if plat == "win32" and registry_entries:
        missing_from_process = [
            entry
            for entry in registry_entries
            if not _contains_path(proc_entries, entry, plat)
        ]
        # Flag restart specifically if an aestra/python scripts entry is in registry but absent from current shell
        aestra_related_missing = [
            entry
            for entry in missing_from_process
            if "aestra" in entry.lower()
            or normalize_path_entry(entry, plat)
            == normalize_path_entry(scripts_dir, plat)
            or (
                user_scripts_dir is not None
                and normalize_path_entry(entry, plat)
                == normalize_path_entry(user_scripts_dir, plat)
            )
        ]
        if aestra_related_missing:
            restart_required = True
            issues.append(
                PathIssue(
                    code="STALE_TERMINAL_PATH",
                    severity="FAIL" if active_exe is None else "WARN",
                    summary=(
                        "Current terminal PATH is older than your saved system/user PATH "
                        f"(missing: {', '.join(aestra_related_missing)})."
                    ),
                    why=(
                        "Terminals opened before installing or upgrading Aestra keep an "
                        "old copy of PATH in memory."
                    ),
                    recovery="Close and reopen your terminal window (or start a new tab) and run `aestra doctor` again.",
                )
            )

    # 2. Check if aestra is completely missing from PATH
    if active_exe is None:
        preferred_dir = (
            user_scripts_dir
            if (aestra_in_user_scripts and user_scripts_dir)
            else scripts_dir
        )
        if not restart_required:
            if (
                user_scripts_dir
                and aestra_in_user_scripts
                and not _contains_path(proc_entries, user_scripts_dir, plat)
            ):
                issues.append(
                    PathIssue(
                        code="PIP_USER_SCRIPTS_MISSING",
                        severity="FAIL",
                        summary=(
                            f"`aestra` is installed in pip user Scripts ({user_scripts_dir}) "
                            "which is not on PATH."
                        ),
                        why=(
                            "`pip install --user` places executables in the user Scripts "
                            "folder, which is often omitted from default PATH."
                        ),
                        recovery=_format_add_to_path_hint(user_scripts_dir, plat),
                    )
                )
            elif aestra_in_scripts and not _contains_path(
                proc_entries, scripts_dir, plat
            ):
                issues.append(
                    PathIssue(
                        code="SCRIPTS_DIR_NOT_ON_PATH",
                        severity="FAIL",
                        summary=(
                            f"`aestra` exists in {scripts_dir}, which is not on PATH."
                        ),
                        why="Your shell cannot resolve `aestra` unless its directory is listed in PATH.",
                        recovery=_format_add_to_path_hint(scripts_dir, plat),
                    )
                )
            else:
                issues.append(
                    PathIssue(
                        code="AESTRA_NOT_ON_PATH",
                        severity="FAIL",
                        summary="`aestra` executable was not found on PATH.",
                        why=(
                            "Running `aestra` directly fails with 'not recognized' until the "
                            "install/Scripts directory is on PATH."
                        ),
                        recovery=(
                            f"{_format_add_to_path_hint(preferred_dir, plat)} "
                            "(Or run via `python -m src.cli` in the repo / installed env.)"
                        ),
                    )
                )
    else:
        # Even if an executable is found, warn if pip --user scripts dir has aestra & isn't on PATH
        if (
            user_scripts_dir
            and aestra_in_user_scripts
            and not _contains_path(proc_entries, user_scripts_dir, plat)
        ):
            issues.append(
                PathIssue(
                    code="PIP_USER_SCRIPTS_MISSING",
                    severity="WARN",
                    summary=(
                        f"pip user Scripts directory ({user_scripts_dir}) contains `aestra` "
                        "but is not on PATH."
                    ),
                    why="Another install is currently shadowing your pip --user install.",
                    recovery=_format_add_to_path_hint(user_scripts_dir, plat),
                )
            )

    # 3. Check for stale Aestra entries on PATH (removed/missing directories)
    stale_entries = [
        entry
        for entry in proc_entries
        if "aestra" in entry.lower() and not dir_exists(entry)
    ]
    if stale_entries:
        issues.append(
            PathIssue(
                code="STALE_PATH_ENTRY",
                severity="WARN",
                summary=f"PATH contains removed or non-existent Aestra directory: {', '.join(stale_entries)}.",
                why="Leftover PATH entries from prior installs can slow command lookup or point to broken versions.",
                recovery=(
                    "Open Environment Variables (or your shell profile) and remove the missing "
                    f"entry: {', '.join(stale_entries)}"
                ),
            )
        )

    # 4. Check for multiple Aestra installations on PATH (shadowing)
    dedup_execs: list[str] = []
    seen_norm: set[str] = set()
    for exe in execs:
        norm = normalize_path_entry(exe, plat)
        if norm not in seen_norm:
            seen_norm.add(norm)
            dedup_execs.append(exe)

    if len(dedup_execs) > 1:
        winner = dedup_execs[0]
        shadowed = dedup_execs[1:]
        issues.append(
            PathIssue(
                code="MULTIPLE_INSTALLS",
                severity="WARN",
                summary=(
                    f"Multiple `aestra` installs found on PATH; winning binary is {winner} "
                    f"(shadowing: {', '.join(shadowed)})."
                ),
                why=(
                    "An older or conflicting install earlier in PATH overrides newer installs "
                    "(like MSI vs pip)."
                ),
                recovery=(
                    "Remove the unwanted install or reorder PATH so your preferred install "
                    "directory appears first."
                ),
            )
        )

    status = "PASS"
    if any(issue.severity == "FAIL" for issue in issues):
        status = "FAIL"
    elif any(issue.severity == "WARN" for issue in issues):
        status = "WARN"

    return PathDiagnosisReport(
        status=status,
        active_executable=active_exe,
        all_executables=dedup_execs,
        scripts_dir=scripts_dir,
        user_scripts_dir=user_scripts_dir,
        restart_required=restart_required,
        issues=issues,
    )


def _read_windows_registry_paths() -> tuple[str | None, str | None]:
    """Reads User and Machine PATH values from the Windows registry safely."""
    if sys.platform != "win32":
        return None, None
    try:
        import winreg
    except ImportError:
        return None, None

    user_path: str | None = None
    machine_path: str | None = None

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            val, _ = winreg.QueryValueEx(key, "Path")
            if isinstance(val, str):
                user_path = val
    except OSError:
        pass

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "Path")
            if isinstance(val, str):
                machine_path = val
    except OSError:
        pass

    return user_path, machine_path


def _find_all_aestra_on_path(process_path: str | None) -> list[str]:
    """Finds all `aestra` executables along process PATH in lookup order."""
    candidates: list[str] = []
    entries = split_path_entries(process_path)
    names = (
        ["aestra.exe", "aestra.bat", "aestra.cmd", "aestra"]
        if sys.platform == "win32"
        else ["aestra"]
    )
    for entry in entries:
        dir_path = Path(os.path.expandvars(entry))
        if not dir_path.is_dir():
            continue
        for name in names:
            cand = dir_path / name
            if cand.is_file():
                candidates.append(str(cand))
                break

    which_res = shutil.which("aestra")
    if which_res:
        which_parent = str(Path(which_res).parent)
        if _contains_path(entries, which_parent, sys.platform) and not _contains_path(
            candidates, which_res, sys.platform
        ):
            candidates.insert(0, which_res)
    return candidates


def _dir_has_aestra(directory: str | None) -> bool:
    if not directory:
        return False
    p = Path(directory)
    if not p.is_dir():
        return False
    names = (
        ("aestra.exe", "aestra.bat", "aestra.cmd")
        if sys.platform == "win32"
        else ("aestra",)
    )
    return any((p / name).is_file() for name in names)


def collect_path_diagnosis() -> PathDiagnosisReport:
    """Collects live host environment PATH data and runs pure diagnostics."""
    process_path = os.environ.get("PATH", "")
    scripts_dir = sysconfig.get_path("scripts") or str(Path(sys.executable).parent)

    user_scripts_dir: str | None = None
    try:
        scheme = "nt_user" if sys.platform == "win32" else "posix_user"
        user_scripts_dir = sysconfig.get_path("scripts", scheme=scheme)
    except (KeyError, ValueError, OSError):
        user_base = site.getuserbase()
        if user_base:
            sub = "Scripts" if sys.platform == "win32" else "bin"
            user_scripts_dir = str(Path(user_base) / sub)

    reg_user, reg_machine = _read_windows_registry_paths()
    found_execs = _find_all_aestra_on_path(process_path)

    return analyze_path_state(
        process_path=process_path,
        scripts_dir=scripts_dir,
        user_scripts_dir=user_scripts_dir,
        registry_user_path=reg_user,
        registry_machine_path=reg_machine,
        discovered_executables=found_execs,
        aestra_in_scripts=_dir_has_aestra(scripts_dir),
        aestra_in_user_scripts=_dir_has_aestra(user_scripts_dir),
        platform_name=sys.platform,
    )
