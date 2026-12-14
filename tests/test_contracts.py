from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from src import (
    CheckerMode,
    Config,
    ExecutionResult,
    ExecutionStatus,
    Fuzzer,
    Judge,
    Minimizer,
    TestCase,
)
from src.cli import _safe_console_text, doctor_command, uninstall_command
from src.cli import main as cli_main
from src.config import ExecutionLimits
from src.engine import BaseEngine
from src.runner import BatchRunner

SNAPSHOTS_DIR = Path(__file__).resolve().parent / "snapshots"


def validate_against_schema(
    payload: Any, schema: dict[str, Any], path: str = "$"
) -> None:
    """Strictly validates a JSON payload against a golden schema snapshot."""
    kind = schema["type"]
    if kind == "object":
        if not isinstance(payload, dict):
            raise AssertionError(
                f"{path}: expected object, got {type(payload).__name__}"
            )
        props: dict[str, Any] = schema["properties"]
        if schema.get("strict_keys", True):
            actual_keys = set(payload.keys())
            expected_keys = set(props.keys())
            if actual_keys != expected_keys:
                missing = sorted(expected_keys - actual_keys)
                extra = sorted(actual_keys - expected_keys)
                raise AssertionError(
                    f"{path}: key mismatch (missing={missing}, extra={extra})"
                )
        for key, subschema in props.items():
            if key not in payload:
                raise AssertionError(f"{path}.{key}: missing required key")
            validate_against_schema(payload[key], subschema, f"{path}.{key}")
    elif kind == "list":
        if not isinstance(payload, list):
            raise AssertionError(f"{path}: expected list, got {type(payload).__name__}")
        item_schema = schema["items"]
        for idx, item in enumerate(payload):
            validate_against_schema(item, item_schema, f"{path}[{idx}]")
    elif kind == "str":
        if not isinstance(payload, str):
            raise AssertionError(f"{path}: expected str, got {type(payload).__name__}")
    elif kind == "str_or_null":
        if payload is not None and not isinstance(payload, str):
            raise AssertionError(
                f"{path}: expected str or null, got {type(payload).__name__}"
            )
    elif kind == "bool":
        if not isinstance(payload, bool):
            raise AssertionError(f"{path}: expected bool, got {type(payload).__name__}")
    elif kind == "int":
        if isinstance(payload, bool) or not isinstance(payload, int):
            raise AssertionError(f"{path}: expected int, got {type(payload).__name__}")
        if "min" in schema and payload < schema["min"]:
            raise AssertionError(f"{path}: {payload} < min {schema['min']}")
    elif kind == "number":
        if isinstance(payload, bool) or not isinstance(payload, (int, float)):
            raise AssertionError(
                f"{path}: expected number, got {type(payload).__name__}"
            )
        if "min" in schema and payload < schema["min"]:
            raise AssertionError(f"{path}: {payload} < min {schema['min']}")
    else:
        raise AssertionError(f"{path}: unsupported schema type '{kind}'")


class _OutOfOrderSyncEngine(BaseEngine):
    """Test engine that forces case 0 to finish after later cases without sleep."""

    def __init__(self) -> None:
        self._later_done = threading.Event()

    def execute(
        self,
        source_path: Path,
        limits: ExecutionLimits,
        input_data: str = "",
        args: list[str] | None = None,
    ) -> ExecutionResult:
        if input_data.strip() == "slow_first":
            self._later_done.wait(timeout=5.0)
        else:
            self._later_done.set()

        return ExecutionResult(
            status=ExecutionStatus.OK,
            stdout=f"OUT:{input_data.strip()}\n",
            exit_code=0,
            cpu_time_ms=1.5,
            peak_memory_bytes=1024 * 1024,
        )


class ContractAndMultiWorkerTests(unittest.TestCase):
    def _load_schema(self, filename: str) -> dict[str, Any]:
        raw = (SNAPSHOTS_DIR / filename).read_text(encoding="utf-8")
        data = json.loads(raw)
        assert isinstance(data, dict)
        return data

    def test_schema_validator_catches_drift(self) -> None:
        schema = self._load_schema("fuzz_json_schema.json")
        valid = {
            "found_bug": False,
            "iterations_run": 1,
            "failing_input": None,
            "minimized_input": None,
            "oracle_output": None,
            "error_message": None,
            "engine": "fallback",
            "engine_precision": "wall-clock timing, approximate",
        }
        validate_against_schema(valid, schema)

        broken_missing = dict(valid)
        broken_missing.pop("engine_precision")
        with self.assertRaises(AssertionError):
            validate_against_schema(broken_missing, schema)

        broken_extra = dict(valid)
        broken_extra["unexpected_field"] = 123
        with self.assertRaises(AssertionError):
            validate_against_schema(broken_extra, schema)

        broken_type = dict(valid)
        broken_type["iterations_run"] = "1"
        with self.assertRaises(AssertionError):
            validate_against_schema(broken_type, schema)

    def test_run_json_contract_snapshot(self) -> None:
        schema = self._load_schema("run_json_schema.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            sol = Path(tmpdir) / "sol.py"
            sol.write_text(
                "import sys; print(sys.stdin.read().strip())\n", encoding="utf-8"
            )

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli_main(["run", str(sol), "--input", "hello", "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(buf.getvalue())
            validate_against_schema(payload, schema)
            self.assertEqual(payload["status"], "OK")
            self.assertEqual(payload["stdout"].strip(), "hello")

    def test_test_json_contract_snapshot(self) -> None:
        schema = self._load_schema("test_json_schema.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            folder = Path(tmpdir)
            sol = folder / "sol.py"
            sol.write_text(
                "import sys\n"
                "x = int(sys.stdin.read().strip())\n"
                "if x == 3:\n"
                "    sys.exit(2)\n"
                "print(x * 2 if x != 2 else 999)\n",
                encoding="utf-8",
            )
            cases_dir = folder / "cases"
            cases_dir.mkdir()
            for idx, (inp, out) in enumerate(
                [("1\n", "2\n"), ("2\n", "4\n"), ("3\n", "6\n"), ("4\n", "8\n")],
                start=1,
            ):
                (cases_dir / f"{idx:02d}.in").write_text(inp, encoding="utf-8")
                (cases_dir / f"{idx:02d}.out").write_text(out, encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli_main(
                    [
                        "test",
                        str(sol),
                        "--cases",
                        str(cases_dir),
                        "--workers",
                        "2",
                        "--json",
                    ]
                )
            self.assertEqual(code, 1)
            payload = json.loads(buf.getvalue())
            validate_against_schema(payload, schema)
            self.assertEqual(payload["total"], 4)
            self.assertEqual(payload["passed"], 2)
            self.assertFalse(payload["is_all_passed"])
            self.assertEqual(
                [r["case_name"] for r in payload["results"]],
                ["01.in", "02.in", "03.in", "04.in"],
            )

    def test_fuzz_json_contract_snapshot_pass_and_fail(self) -> None:
        schema = self._load_schema("fuzz_json_schema.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            folder = Path(tmpdir)
            clean_sol = folder / "clean.py"
            clean_sol.write_text(
                "import sys; print(' '.join(sys.stdin.read().split()))\n",
                encoding="utf-8",
            )
            oracle_sol = folder / "oracle.py"
            oracle_sol.write_text(
                "import sys; print(' '.join(sys.stdin.read().split()))\n",
                encoding="utf-8",
            )

            buf_pass = io.StringIO()
            with redirect_stdout(buf_pass):
                code_pass = cli_main(
                    [
                        "fuzz",
                        str(clean_sol),
                        "--oracle",
                        str(oracle_sol),
                        "--iterations",
                        "3",
                        "--workers",
                        "2",
                        "--json",
                    ]
                )
            self.assertEqual(code_pass, 0)
            payload_pass = json.loads(buf_pass.getvalue())
            validate_against_schema(payload_pass, schema)
            self.assertFalse(payload_pass["found_bug"])
            self.assertEqual(payload_pass["iterations_run"], 3)

            buggy_sol = folder / "buggy.py"
            buggy_sol.write_text("print(-123456)\n", encoding="utf-8")

            buf_fail = io.StringIO()
            with redirect_stdout(buf_fail):
                code_fail = cli_main(
                    [
                        "fuzz",
                        str(buggy_sol),
                        "--oracle",
                        str(oracle_sol),
                        "--iterations",
                        "4",
                        "--workers",
                        "2",
                        "--minimize",
                        "--json",
                    ]
                )
            self.assertEqual(code_fail, 1)
            payload_fail = json.loads(buf_fail.getvalue())
            validate_against_schema(payload_fail, schema)
            self.assertTrue(payload_fail["found_bug"])
            self.assertIsNotNone(payload_fail["failing_input"])
            self.assertIsNotNone(payload_fail["minimized_input"])

    def test_multiworker_cli_determinism_matrix(self) -> None:
        schema = self._load_schema("test_json_schema.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            folder = Path(tmpdir)
            sol = folder / "sol.py"
            sol.write_text(
                "import sys\n"
                "val = int(sys.stdin.read().strip())\n"
                "print(val + 1 if val != 4 else -1)\n",
                encoding="utf-8",
            )
            cases_dir = folder / "cases"
            cases_dir.mkdir()
            expected_names: list[str] = []
            for i in range(1, 7):
                name = f"{i:02d}.in"
                expected_names.append(name)
                (cases_dir / name).write_text(f"{i}\n", encoding="utf-8")
                (cases_dir / f"{i:02d}.out").write_text(f"{i + 1}\n", encoding="utf-8")

            for workers in (1, 2, 4):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = cli_main(
                        [
                            "test",
                            str(sol),
                            "--cases",
                            str(cases_dir),
                            "--workers",
                            str(workers),
                            "--json",
                        ]
                    )
                self.assertEqual(code, 1)
                payload = json.loads(buf.getvalue())
                validate_against_schema(payload, schema)
                self.assertEqual(payload["total"], 6)
                self.assertEqual(payload["passed"], 5)
                self.assertEqual(payload["overall_verdict"], "WRONG_ANSWER")
                self.assertEqual(
                    [r["case_name"] for r in payload["results"]],
                    expected_names,
                )
                actual_passed = sum(1 for r in payload["results"] if r["is_accepted"])
                self.assertEqual(actual_passed, payload["passed"])

    def test_multiworker_preserves_case_order_when_finishing_out_of_order(self) -> None:
        runner = BatchRunner(engine=_OutOfOrderSyncEngine())
        cases = [
            TestCase(
                name="01_slow.in",
                input_data="slow_first",
                expected_output="OUT:slow_first",
            ),
            TestCase(
                name="02_fast.in", input_data="fast_a", expected_output="OUT:fast_a"
            ),
            TestCase(
                name="03_fast.in", input_data="fast_b", expected_output="OUT:fast_b"
            ),
            TestCase(
                name="04_fast.in", input_data="fast_c", expected_output="OUT:wrong"
            ),
        ]
        batch = runner.evaluate_cases(
            Path("dummy.py"),
            cases,
            ExecutionLimits(),
            mode=CheckerMode.TOKEN,
            workers=4,
        )
        self.assertEqual(batch.total, 4)
        self.assertEqual(batch.passed, 3)
        self.assertEqual(batch.overall_verdict, "WRONG_ANSWER")
        self.assertEqual(
            [r.case_name for r in batch.results],
            ["01_slow.in", "02_fast.in", "03_fast.in", "04_fast.in"],
        )

    def test_python_sdk_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            folder = Path(tmpdir)
            sol = folder / "sol.py"
            sol.write_text(
                "import sys\n"
                "nums = [int(x) for x in sys.stdin.read().split()]\n"
                "print(sum(nums))\n",
                encoding="utf-8",
            )
            judge = Judge(config=Config(time_limit_ms=2000, memory_limit_mb=256))
            single = judge.run_single(sol, input_data="10 20\n")
            self.assertEqual(single.status, ExecutionStatus.OK)
            self.assertEqual(single.stdout.strip(), "30")

            batch = judge.run(
                sol,
                test_cases=[
                    TestCase(name="c1", input_data="1 2\n", expected_output="3"),
                    TestCase(name="c2", input_data="4 5\n", expected_output="9"),
                ],
                workers=2,
            )
            self.assertEqual(batch.total, 2)
            self.assertEqual(batch.passed, 2)
            self.assertEqual(batch.overall_verdict, "ACCEPTED")

            fuzzer = Fuzzer(
                target_binary=sol,
                oracle=lambda inp: str(sum(int(x) for x in inp.split())),
                generator=lambda idx: f"{idx} {idx + 1}\n",
                config=judge.config,
            )
            fuzz_res = fuzzer.run(iterations=3, workers=2)
            self.assertFalse(fuzz_res.found_bug)
            self.assertEqual(fuzz_res.iterations_run, 3)

            buggy = folder / "buggy.py"
            buggy.write_text("import sys; sys.exit(1)\n", encoding="utf-8")
            minimized = Minimizer(target_binary=buggy, config=judge.config).minimize(
                "1 2 3\n4 5 6\n"
            )
            self.assertTrue(len(minimized) > 0)

    def test_cp1252_console_encoding_safety(self) -> None:
        raw_stream = io.BytesIO()
        cp1252_out = io.TextIOWrapper(raw_stream, encoding="cp1252")
        with (
            redirect_stdout(cp1252_out),
            patch("builtins.input", return_value="n"),
            patch("src.cli.check_for_updates", return_value="v9.9.9"),
        ):
            self.assertEqual(uninstall_command(), 0)
            self.assertEqual(doctor_command(), 0)
            print(_safe_console_text("Aestra • ★ ╭─╮"))
            cp1252_out.flush()

        rendered = raw_stream.getvalue().decode("cp1252")
        self.assertIn("Aestra Uninstaller Wizard", rendered)
        self.assertIn("Update Alert", rendered)
        self.assertIn("v9.9.9", rendered)


if __name__ == "__main__":
    unittest.main()
