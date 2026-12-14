# Aestra
Deterministic local judge, concurrent fuzzer, and test-case minimizer with microsecond kernel telemetry.

[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![CI](https://github.com/Elitsuv/aestra/actions/workflows/ci.yml/badge.svg)](https://github.com/Elitsuv/aestra/actions/workflows/ci.yml)

---

## Problem

Local code runners and test harnesses fail competitive programmers and systems engineers in three fundamental ways:

1. **Jitter & Inaccurate Telemetry**: Measuring execution with naive wall-clock timers (`time.time()` or shell `time`) includes operating system scheduling jitter, paging latency, and background system interference. Solutions pass locally only to fail with Time Limit Exceeded (TLE) on online judges.
2. **Missing Memory Enforcement**: Standard subprocess runners cannot track peak working-set RAM or enforce hard limits. Memory allocation spikes and leaks go completely undetected until a remote platform issues Memory Limit Exceeded (MLE).
3. **Leaked Processes & Inefficient Debugging**: Subprocess timeouts frequently leave orphan child processes executing in the background, skewing subsequent runs. When differential stress testing does find a failure, the input is typically thousands of lines of noise, forcing tedious manual reduction.

---

## Solution

Aestra provides deterministic local judgment by decoupling execution telemetry from host jitter and enforcing hardware-level constraints directly:

- **Microsecond Kernel Telemetry**: Measures actual user and kernel CPU time down to microseconds (`rusage` on POSIX systems, `K32GetProcessMemoryInfo` on Windows), completely isolating benchmarks from OS scheduling anomalies.
- **Hardware-Enforced Resource Constraints**: Imposes hard limits on CPU duration, peak memory address space (`RLIMIT_AS`), and maximum output volume. Violating allocations trigger immediate termination.
- **Tree-Scoped Process Isolation**: Executes all targets in isolated sessions, ensuring full tree termination on timeout or failure with zero orphaned zombie processes.
- **Concurrent Fuzzing & Hierarchical Minimization**: Multi-threaded fuzzing stress-tests targets against an oracle at scale. When a failure is detected, an automated hierarchical delta-debugging (DDmin) engine shrinks the counterexample to its minimal irreducible reproduction.
- **Universal Dual-Engine Architecture**: Employs a compiled Rust core via PyO3 for zero-overhead POSIX isolation, alongside an immediate zero-compiler fallback that provides native kernel memory telemetry on Windows without requiring a C++ or Rust toolchain.

---

## Features

- **Hardware-enforced CPU and memory limits**: Enforces CPU timeouts and peak RAM quotas with hard OS-level termination.
- **Microsecond-resolution telemetry**: Reports exact process CPU runtime and peak physical memory consumption.
- **Concurrent fuzzing + delta-debugging minimizer**: High-throughput multi-threaded randomized stress testing paired with automated line- and token-level input minimization.
- **Multi-language support with caching**: Native zero-configuration compilation for C++, C, Rust, and Go with SHA-256 binary caching, plus direct execution for Python.
- **Interactive CLI + Python SDK**: Features both a terminal interface and a scriptable Python SDK for CI/CD and custom judges.
- **Cross-platform (native + fallback)**: High-performance Rust PyO3 core for POSIX systems and pure kernel API querying on Windows.

---

## Installation

### Windows (Native MSI Installer)

Download the latest `Aestra-Setup.msi` from [Releases](https://github.com/Elitsuv/aestra/releases).

Double-click to install. The installer registers `aestra` on your system `PATH`, adds a desktop shortcut, and enables clean 1-click uninstallation from Windows Settings. Upgrades are seamless: installing a newer `.msi` replaces prior versions automatically via Windows MSI `MajorUpgrade`.

Alternatively, install via Windows Package Manager:
```powershell
winget install Aestra.Aestra
```

### Manual / Cross-Platform Setup

Requirements: Python 3.10+ (and optionally Rust 1.75+ for the POSIX native core).

```bash
git clone https://github.com/Elitsuv/aestra.git
cd aestra

# Install directly in editable mode
pip install -e .

# Or build the native Rust extension (POSIX)
pip install maturin
maturin develop
```

Verify the installation:

```bash
aestra doctor
```

---

## Quick Start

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
aestra run solution.cpp --time-limit 1000 --memory-limit 256
# Or omit the path when a single solution file is in the current directory:
aestra run --input "10 20"
```

Output:
```text
  +-- [Telemetry] ----------------------------------------------+
  |  Status     : OK                                             |
  |  CPU Time   : 14.2ms                                         |
  |  Peak Memory: 3.1MB                                          |
  |  Exit Code  : 0                                              |
  +-------------------------------------------------------------+
```

### 3. Batch Test Suite Evaluation

Test your solution against testcases with parallel multi-worker execution and automatic file & `cases/` directory discovery:

```bash
# Auto-discovers solution file AND ./cases, ./testcases, or ./tests:
aestra test --workers 4

# Or specify files, custom directory, and comparison mode explicitly:
aestra test solution.py --cases ./cases --workers 4 --mode float --epsilon 1e-6
```

Output:
```text
  +-- [Batch Runner] -------------------------------------------+
  |  Binary : solution.py                                      |
  |  Cases  : 8 testcases from cases/, 4 workers               |
  |  Limits : 2000ms CPU, 512MB RAM                            |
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

### 4. Machine Integration (`--json` Contract)

Aestra emits structured JSON output across commands for scriptability, external judge harnesses, and desktop frontends:

```bash
aestra test solution.py --json
aestra run solution.cpp --json
aestra fuzz solution.py --json
aestra doctor --json
aestra new --lang py --template --json
```

### 5. Concurrent Fuzzing & Automated Minimization

Stress-test a solution against a reference oracle across multiple worker threads and automatically minimize counterexamples:

```bash
aestra fuzz solution.py --oracle reference.py --iterations 500 --workers 4 --minimize
```

When a divergence occurs, Aestra reports the failure and minimizes the input:
```text
  +-- [Concurrent Fuzzer] --------------------------------------+
  |  Target     : solution.py                                   |
  |  Oracle     : reference.py                                  |
  |  Iterations : 500                                           |
  |  Workers    : 4                                             |
  +-------------------------------------------------------------+

  [BUG DISCOVERED] at iteration 84!
  Error: Wrong Answer: Output mismatch.

  [Minimizing] Delta-debugging failing input...
  [Minimization complete]

[Minimal Reproducible Input]
-1
```

### 6. Interactive Terminal Shell

Launch the interactive console dashboard by running `aestra` without arguments. You can set your default language (`[8]`), paste code and sample cases right in the terminal (`[7]`), or leave file prompts blank to auto-detect files in your current folder:

```bash
aestra
```

> [!TIP]
> If `aestra` is not recognized in your terminal after installing, run `python -m src.cli doctor` to check your `PATH` setup. See the [User Guide](docs/USER_GUIDE.md) for a full walkthrough.

---

## Python SDK

Aestra provides a programmatic API for integrating local judging, fuzzing, and minimization into custom pipelines.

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
batch = judge.run("solution.py", cases_dir="./cases")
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

if report.found_bug:
    print(f"Divergence found on input: {report.failing_input}")

    # 4. Minimize failing input using delta debugging
    minimizer = Minimizer(target_binary="solution.py", oracle=brute_force_oracle)
    minimal_input = minimizer.minimize(report.failing_input)
    print(f"Minimal reproduction: {minimal_input}")
```

---

## License

Distributed under the [MIT License](LICENSE).
