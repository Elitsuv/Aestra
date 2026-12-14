<div align="center">

  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg">
    <img alt="Aestra — Deterministic Local Judge and Concurrent Fuzzer" src="docs/assets/banner-light.svg" width="100%">
  </picture>

  <br><br>

  <img src="assets/aestra.png" width="56" alt="Aestra Icon">

  <h3>Deterministic local judge, concurrent fuzzer, and DDmin test-case minimizer with microsecond kernel telemetry.</h3>

  <p>
    <a href="https://github.com/Elitsuv/aestra/releases"><img src="https://img.shields.io/badge/version-v0.2.1-2563eb.svg?style=flat-square" alt="Version v0.2.1"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-16a34a.svg?style=flat-square" alt="MIT License"></a>
    <a href="https://github.com/Elitsuv/aestra/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Elitsuv/aestra/ci.yml?branch=main&style=flat-square&label=CI" alt="CI Status"></a>
    <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.10%2B-3776ab.svg?style=flat-square" alt="Python 3.10+"></a>
    <a href="https://elitsuv.github.io/aestra/"><img src="https://img.shields.io/badge/docs-live-0891b2.svg?style=flat-square" alt="Live Documentation"></a>
  </p>

  <p>
    <a href="#installation">Installation</a> •
    <a href="#30-second-quickstart">Quickstart</a> •
    <a href="#feature-matrix">Features</a> •
    <a href="#python-sdk">Python SDK</a> •
    <a href="docs/USER_GUIDE.md">User Guide</a>
  </p>

</div>

---

## Why Aestra

Local code runners and ad-hoc test scripts break down under competitive programming workloads:

| Challenge with Naive Runners | How Aestra Solves It |
| :--- | :--- |
| **Scheduling jitter & inaccurate timers** (`time.time()`, shell `time`) skew benchmarks and hide TLEs. | **Microsecond kernel telemetry** measures true user + kernel CPU via `wait4`/`rusage` on POSIX and `K32GetProcessMemoryInfo` on Windows. |
| **No hard RAM enforcement** lets memory spikes go unnoticed until remote judge MLE. | **Hardware resource ceilings** enforce CPU time, peak RAM (`RLIMIT_AS` / working-set inspection), and output size limits. |
| **Orphaned child processes & noisy failures** leave zombie processes and 1,000-line failing inputs. | **Tree-scoped isolation** terminates full process trees on timeout, while **DDmin minimization** shrinks counterexamples to minimal inputs. |

---

## Feature Matrix

| Capability | Details |
| :--- | :--- |
| **Dual-Engine Sandbox** | Rust PyO3 native POSIX core (`setrlimit`, `wait4`) + cross-platform `SubprocessEngine` with Windows kernel memory queries |
| **Multi-Language Support** | Zero-config compilation with SHA-256 caching for **C++**, **C**, **Rust**, **Go**, direct **Python**, and prebuilt binaries |
| **Output Checkers** | `token`, `exact`, `ignore_whitespace`, and `float` (`--epsilon`) numerical tolerance + SDK `CallableChecker` |
| **Batch Test Runner** | Parallel multi-worker evaluation (`--workers`) with deterministic case ordering & auto-discovery of `cases/` / `testcases/` / `tests/` |
| **Concurrent Fuzzer & Minimizer** | Multi-threaded differential stress testing against an oracle + hierarchical delta-debugging (`--minimize`) |
| **Automation & Scripting** | Structured `--json` output contract across `run`, `test`, `fuzz`, and `doctor` + `NO_COLOR` / `--no-color` support |
| **Interactive Terminal UI** | Menu-driven console (`aestra`) with drag-and-drop path cleanup, toolchain doctor, and cache manager |

---

## Installation

### Windows (Native MSI Installer)

1. Download `Aestra-Setup-0.2.1.msi` (or `Aestra-Setup.msi`) from [GitHub Releases](https://github.com/Elitsuv/aestra/releases).
2. Double-click to install. The WiX installer registers `aestra` on your user `PATH`, creates Start Menu & Desktop shortcuts, and supports clean upgrades via Windows `MajorUpgrade` and 1-click uninstall in Windows Settings.

Or install via Windows Package Manager:

```powershell
winget install Aestra.Aestra
```

### Cross-Platform / From Source

**Requirements:** Python 3.10+ (and optionally Rust 1.75+ for building the POSIX `aestra_core` extension).

```bash
git clone https://github.com/Elitsuv/aestra.git
cd aestra

# Editable Python install (works immediately on Windows, Linux, and macOS)
pip install -e .

# Optional: compile the native Rust POSIX extension
pip install maturin
maturin develop --release
```

Verify your environment and toolchains:

```bash
aestra doctor
```

---

## 30-Second Quickstart

### 1. Create a Solution & Cases Directly in the Terminal

Set your default language once (`cpp`, `py`, `c`, `rs`, or `go`) and create a solution plus sample cases right from the terminal—no manual file setup required:

```bash
# Set your preferred coding language
aestra lang cpp

# Interactive wizard: choose language, paste/write code, add cases/01.in & 01.out
aestra new

# Or create and immediately test a Python solution inline from CLI
aestra new --lang py --code "import sys; print(sum(map(int, sys.stdin.read().split())))" --sample-in "10 20" --sample-out "30" --test
```

### 2. Execute a Single Solution with Telemetry

Run any source file (`.cpp`, `.py`, `.c`, `.rs`, `.go`) or compiled binary under strict resource constraints. If you omit the file path, Aestra auto-detects `solution.*` / `main.*` in your current directory:

```bash
aestra run examples/quickstart/solution.py --input "10 20 30" --time-limit 1000 --memory-limit 256
# Or omit the path when a single solution file is in the current directory:
aestra run --input "10 20"
```

```text
  +-- [Telemetry] ----------------------------------------------+
  |  Status     : OK                                             |
  |  CPU Time   : 14.2ms                                         |
  |  Peak Memory: 3.1MB                                          |
  |  Exit Code  : 0                                              |
  |  Engine     : fallback (wall-clock timing, approximate)      |
  +-------------------------------------------------------------+
```

### 3. Batch Test Suite Evaluation

Test your solution against testcases with parallel multi-worker execution and automatic file & `cases/` directory discovery:

```bash
# Auto-discovers solution file AND ./cases, ./testcases, or ./tests:
aestra test --workers 4

# Or specify files, custom directory, and comparison mode explicitly:
aestra test examples/quickstart/solution.py --cases ./cases --workers 4 --mode float --epsilon 1e-6
```

```text
  +-- [Batch Runner] -------------------------------------------+
  |  Binary : solution.py                                      |
  |  Cases  : 3 testcases from cases/, 4 workers               |
  |  Limits : 2000ms CPU, 512MB RAM                            |
  |  Engine : fallback (wall-clock timing, approximate)        |
  +-------------------------------------------------------------+

  [ACCEPTED]                01.in              18.4ms    9.8MB
  [ACCEPTED]                02.in              16.1ms    9.7MB
  [WRONG_ANSWER]            03.in              17.9ms    9.9MB
      Expected:
      42
      Actual:
      0

  =============================================================
  Summary: 2/3 accepted (FAILED) * 52.4ms * 9.9MB
  =============================================================
```

### 4. Concurrent Fuzzing & Automated Minimization

Stress-test a solution against a reference oracle and shrink failing inputs with hierarchical delta debugging:

```bash
aestra fuzz solution.py --oracle reference.py --iterations 500 --workers 4 --minimize
```

```text
  +-- [Concurrent Fuzzer] --------------------------------------+
  |  Target     : solution.py                                   |
  |  Oracle     : reference.py                                  |
  |  Iterations : 500                                           |
  |  Workers    : 4                                             |
  |  Engine     : fallback (wall-clock timing, approximate)     |
  +-------------------------------------------------------------+

  [BUG DISCOVERED] at iteration 84!
  Error: Wrong Answer: Output mismatch.

  [Minimizing] Delta-debugging failing input...
  [Minimization complete]

[Minimal Reproducible Input]
-1
```

### 5. Machine Integration (`--json` Contract)

Every primary command emits a strict, deterministic JSON schema for scripts, editors, and CI integrations:

```bash
aestra run solution.cpp --json
aestra test solution.py --json
aestra fuzz solution.py --json
aestra doctor --json
aestra new --lang py --template --json
```

### 6. Interactive Terminal Shell

Launch the interactive terminal dashboard by running `aestra` with no arguments. You can set your default language (`[8]`), paste code and sample cases right in the terminal (`[7]`), or leave file prompts blank to auto-detect files in your current folder:

```bash
aestra
```

> [!TIP]
> If `aestra` is not recognized in your terminal after installing, run `python -m src.cli doctor` to check your `PATH` setup. See the [User Guide](docs/USER_GUIDE.md) for a full walkthrough.

---

## Python SDK

Embed Aestra's judge, fuzzer, and minimizer directly in Python test harnesses and custom graders:

```python
from src import (
    CheckerMode,
    Config,
    ExecutionStatus,
    Fuzzer,
    Judge,
    Minimizer,
    TestCase,
)

# 1. Run a single execution under strict limits
judge = Judge(config=Config(time_limit_ms=1000, memory_limit_mb=256))
result = judge.run_single("solution.py", input_data="10 20\n")

if result.is_success:
    print(
        f"Output: {result.stdout.strip()} ({result.cpu_time_ms:.1f}ms, {result.peak_memory_mb:.1f}MB)"
    )

# 2. Evaluate batch test cases (directory or in-memory)
batch = judge.run("solution.py", cases_dir="./cases", workers=4)
print(f"Verdict: {batch.overall_verdict} ({batch.passed}/{batch.total} passed)")


# 3. Concurrent fuzzing against an oracle function or binary
def brute_force_oracle(inp: str) -> str:
    nums = [int(x) for x in inp.split()]
    return str(sum(nums))


fuzzer = Fuzzer(
    target_binary="solution.py",
    oracle=brute_force_oracle,
    config=Config(time_limit_ms=500),
)
report = fuzzer.run(iterations=200, workers=4)

if report.found_bug and report.failing_input:
    print(f"Divergence found on input: {report.failing_input}")

    # 4. Minimize failing input using delta debugging
    minimizer = Minimizer(target_binary="solution.py", oracle=brute_force_oracle)
    minimal_input = minimizer.minimize(report.failing_input)
    print(f"Minimal reproduction: {minimal_input}")
```

---

## Documentation & Community

- **[User Guide](docs/USER_GUIDE.md)** — Complete walkthrough for competitive programming contests, test setup, modes, and fuzzing
- **[Live Documentation Site](https://elitsuv.github.io/aestra/)** — Architecture deep-dive, API reference, and changelog
- **[Contributing Guidelines](contributing.md)** — Local dev setup, Python/Rust lint & type standards, and PR checklist
- **[License](LICENSE)** — Distributed under the MIT License
