# Changelog

All notable changes to Aestra will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Planned `v0.2.1` hardening: JSON output contract snapshots and multi-worker determinism tests.
- Windows `PATH` & install diagnostics in `aestra doctor` with exact recovery guidance.
- Repeatable release checklist (`RELEASE.md`) and version-sync verification (`scripts/check_version_sync.py`).

### Fixed
- Clear non-traceback validation errors for empty, whitespace-only, and UTF-8 BOM-only source files (including `--json` error parity).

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
