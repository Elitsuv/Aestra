# Changelog

All notable changes to Aestra will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.2.0] - 2026-12-28

### Added
- Offline glassmorphic **Aestra Studio** desktop app (`aestra app` / `aestra gui`) with zero external downloads or APIs, code editor, testcase manager, Run/Test/Fuzz/Minimize, pre-flight system health modal, local `CHANGELOG.md` updates panel, and Windows Taskbar-pinnable shortcuts (#61).
- Terminal quickstart UX (`src/quickstart.py`), language setup, omitted-path auto-detection, and updated documentation (#58).
- Start Menu shortcuts (`Aestra`, `Aestra CLI`, `Uninstall Aestra`) and packaged `CHANGELOG.md` / `README.md` in the Windows MSI installer (#62).
- JSON output contract snapshot tests and multi-worker determinism checks (#56).
- Windows `PATH` & install diagnostics in `aestra doctor` with exact recovery guidance (#55).
- Repeatable release checklist (`RELEASE.md`) and version/MSI manifest sync checks (`scripts/check_version_sync.py`) (#57).

### Fixed
- POSIX sandbox pipe FD leaks, `setpgid` + process-group `SIGKILL`, non-blocking `>64KB` stdin `poll()`, `output_limit_bytes` enforcement, macOS `ru_maxrss` scaling, and `SubprocessEngine` bounded output streaming with Windows `GetProcessTimes` CPU timing (#60).
- `aestra uninstall` now queries the Windows Uninstall registry for the installed MSI `ProductCode` instead of passing `UpgradeCode` (#62).
- `aestra.bat` wraps `PYTHONPATH` in `setlocal` so it does not leak into the caller's shell (#62).
- Clear non-traceback validation errors for empty, whitespace-only, and UTF-8 BOM-only source files (including `--json` error parity) (#54).

## [1.1.2] - 2026-11-07

### Added
- Smart testcases directory auto-discovery (`cases/`, `testcases/`, `tests/`) when `--cases` is omitted (#47).
- Structured `--json` output contract across `run`, `test`, `fuzz`, and `doctor` (#47).
- Multi-worker test runner (`--workers`) and bounded in-memory testcase caching (#45).
- `FloatToleranceChecker` exposed via `--mode float` and `--epsilon` (#50).
- `NO_COLOR` environment variable and `--no-color` CLI flag support (#51).
- Inline execution engine precision disclosure in CLI telemetry and `--json` payloads (#50).
- Label synchronization workflow with dry-run support (#52).

### Fixed
- Drag-and-drop quoted/PowerShell `&` path sanitization in CLI and interactive shell (#46).
- WiX v4 MSI build path binding and `dotnet` tools resolution in release workflow.

## [1.1.1] - 2026-11-01

### Added
- Start Menu and Windows Search shortcuts in MSI installer (`scripts/aestra.wxs`).
- Modernized interactive CLI dashboard and brand icons.

## [1.1.0] - 2026-10-25

### Added
- Hardware process-tree isolation, environment secret sanitization, and compiler cache hardening (#42).
- Pluggable checker framework (`OutputChecker`, `FloatToleranceChecker`, `CallableChecker`) with output-limit DoS safeguards (#40).
- Competitive programming User Guide (`docs/USER_GUIDE.md`) and quickstart examples (#38).
