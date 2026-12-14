<p align="center">
  <img src="assets/aestra.png" alt="Aestra Logo" width="150" />
</p>

<h1 align="center">Aestra</h1>

<p align="center">
  <strong>Deterministic local judge, concurrent fuzzer, and test-case minimizer with microsecond kernel telemetry.</strong>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.10%2B-brightgreen.svg" alt="Python Version" /></a>
  <a href="https://github.com/Elitsuv/Aestra/releases"><img src="https://img.shields.io/badge/release-v0.2.1-blue.svg" alt="Release v0.2.1" /></a>
  <a href="https://github.com/Elitsuv/Aestra/actions/workflows/ci.yml"><img src="https://github.com/Elitsuv/Aestra/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
</p>

---

> **Release `v0.2.1`:** Current `0.2.x` release series; bug reports and feedback are welcome.

Aestra is a local execution sandbox and competitive programming test runner built to enforce CPU time, peak memory, and output limits deterministically. It uses a compiled Rust POSIX core (`aestra_core`) on Linux/macOS and a zero-compiler Windows kernel fallback (`SubprocessEngine`), while keeping `--json` output strictly structured for scripts, editors, and CI pipelines.

## Highlights

- **Kernel-Level Telemetry**: Measures user/kernel CPU time via `wait4` / `rusage` on POSIX and peak working-set RAM via `K32GetProcessMemoryInfo` on Windows, avoiding wall-clock scheduling noise.
- **Hard Resource & Tree Isolation**: Enforces CPU time, memory, and output byte limits (`OUTPUT_LIMIT_EXCEEDED`), and terminates full process trees on timeout so child processes never leak.
- **Multi-Language Compile Cache**: Zero-configuration compilation for C++, C, Rust, and Go with SHA-256 binary caching in `.aestra/build/`, plus direct execution for Python and prebuilt binaries.
- **Concurrent Fuzzing & DDmin**: Multi-threaded stress testing against an oracle callable or binary, paired with hierarchical delta-debugging (`--minimize`) to shrink failing inputs.
- **Pipeline & CI Friendly**: Deterministic `--json` contracts across `run`, `test`, `fuzz`, and `doctor`, plus `NO_COLOR` / `--no-color` support and safe ASCII fallback on non-UTF8 Windows consoles.

---

## Installation

### Windows (Native MSI Installer)

Download `Aestra-Setup-0.2.1.msi` (or `Aestra-Setup.msi`) from [GitHub Releases](https://github.com/Elitsuv/Aestra/releases) and run the installer, or install via `winget`:

```powershell
winget install Aestra.Aestra
```

### Cross-Platform / From Source

**Requirements:** Python 3.10+ (and optionally Rust 1.75+ for building the POSIX `aestra_core` extension).

```bash
git clone https://github.com/Elitsuv/Aestra.git
cd aestra
pip install -e .
```

To also compile the native Rust POSIX extension:

```bash
pip install maturin
maturin develop --release
```

### Run without adding to `PATH`

If `aestra` is not recognized after installing (common with `pip install --user` on Windows or before opening a new terminal), run it as a module or inspect your `PATH` setup with `doctor`:

```bash
python -m src doctor
```

---

## Quickstart

### 1. Check Environment & `PATH` Health

```bash
aestra doctor
```

### 2. Run a Single Solution with Telemetry

```bash
aestra run examples/quickstart/solution.py --input "10 20 30" --time-limit 1000 --memory-limit 256
```

### 3. Batch Test Against Sample Cases

```bash
# Auto-discovers solution file AND ./cases, ./testcases, or ./tests:
aestra test --workers 4

# Custom directory and floating-point tolerance mode:
aestra test solution.cpp --cases ./cases --workers 4 --mode float --epsilon 1e-6
```

### 4. Concurrent Fuzzing & Automated Minimization

```bash
aestra fuzz solution.py --oracle reference.py --iterations 500 --workers 4 --minimize
```

### 5. Machine-Readable Output (`--json`)

```bash
aestra run solution.cpp --json
aestra test solution.py --json
aestra fuzz solution.py --json
aestra doctor --json
aestra new --lang py --template --json
```

---

## Command Reference

| Command | Description | Key Flags |
| :--- | :--- | :--- |
| `run <binary>` | Execute a source file or binary under resource limits | `--time-limit`, `--memory-limit`, `--input`, `--json` |
| `test <binary>` | Evaluate a batch test suite with parallel workers | `--cases`, `--mode`, `--epsilon`, `--workers`, `--json` |
| `fuzz <binary>` | Run concurrent fuzzing against an oracle or crash limits | `--oracle`, `--iterations`, `--workers`, `--minimize`, `--json` |
| `doctor` | Inspect `PATH` resolution, active engine, and compilers | `--json` |
| `interactive` | Launch the interactive terminal dashboard (also default for `aestra`) | `--no-color` |
| `uninstall` | Launch the local cleanup and uninstallation wizard | `--no-color` |

### Output Comparison Modes (`--mode`)

- `token` *(default)*: Whitespace-normalized token comparison.
- `exact`: Byte-for-byte string equality.
- `ignore_whitespace`: Compares stripped outputs.
- `float`: Relative/absolute numerical comparison with `--epsilon` (default `1e-4`), handling `NaN` and `inf`.

### Global Options

- `--no-color`: Disable ANSI escape sequences (also respected automatically when `NO_COLOR` is set).

> [!TIP]
> If `aestra` is not recognized in your terminal after installing, run `python -m src.cli doctor` to check your `PATH` setup. See the [User Guide](docs/USER_GUIDE.md) for a full walkthrough.

---

## Python SDK

Embed Aestra's judge, fuzzer, and minimizer in custom scripts and grading pipelines:

```python
from src import Config, Fuzzer, Judge, Minimizer, TestCase

judge = Judge(config=Config(time_limit_ms=1000, memory_limit_mb=256))

# 1. Single execution
result = judge.run_single("solution.py", input_data="10 20\n")
if result.is_success:
    print(
        f"{result.stdout.strip()} ({result.cpu_time_ms:.1f}ms, {result.peak_memory_mb:.1f}MB)"
    )

# 2. Batch evaluation (directory or in-memory TestCase list)
batch = judge.run("solution.py", cases_dir="./cases", workers=4)
print(f"Verdict: {batch.overall_verdict} ({batch.passed}/{batch.total})")


# 3. Concurrent fuzzing + delta-debugging minimization
def oracle(inp: str) -> str:
    return str(sum(int(x) for x in inp.split()))


report = Fuzzer("solution.py", oracle=oracle, config=judge.config).run(
    iterations=200, workers=4
)
if report.found_bug and report.failing_input:
    minimal = Minimizer("solution.py", oracle=oracle).minimize(report.failing_input)
    print(f"Minimal counterexample: {minimal}")
```

---

## Security & Safety

**What Aestra enforces:**
- **Environment Sanitization**: `SubprocessEngine` strips environment variables matching sensitive patterns (`KEY`, `TOKEN`, `SECRET`, `AUTH`, `PASS`, `CREDENTIAL`, `PRIVATE`) before spawning targets.
- **Flag Injection & Symlink Defense**: `CompilerManager` rejects filenames starting with `-` and passes `--` before source paths; `BatchRunner` rejects testcase symlinks resolving outside the cases directory.
- **Output Flood Protection**: Truncates `stdout`/`stderr` above `output_limit_bytes` (default `10 MB`) and reports `OUTPUT_LIMIT_EXCEEDED`.
- **Non-Destructive Diagnostics**: `aestra doctor` never modifies your `PATH`; it reports detected issues and prints exact recovery commands.

**Platform limits:**
- Kernel `setrlimit` memory/CPU enforcement via `NativeEngine` (`aestra_core`) is POSIX-only; on Windows, `SubprocessEngine` enforces timeouts via `taskkill /F /T` and measures peak working-set RAM via `K32GetProcessMemoryInfo` (disclosed inline as `fallback (wall-clock timing, approximate)`).

---

## Documentation & License

- **[User Guide](docs/USER_GUIDE.md)** — Walkthrough for setting up testcases, output modes, fuzzing, and interactive usage.
- **[Live Documentation](https://elitsuv.github.io/aestra/)** — Architecture overview, API reference, and release notes.
- **[Contributing Guidelines](contributing.md)** — Local setup, Python/Rust lint & type standards, and PR guidelines.

Distributed under the [MIT License](LICENSE).
