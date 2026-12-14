from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from src.cli import main as cli_main
from src.quickstart import (
    SUPPORTED_LANGUAGES,
    create_solution_workspace,
    find_candidate_sources,
    get_preferred_language,
    is_aestra_discoverable_on_path,
    normalize_language,
    read_multiline_terminal_input,
    set_preferred_language,
)


class QuickstartUXTests(unittest.TestCase):
    def test_language_normalization_and_preferences(self) -> None:
        self.assertEqual(normalize_language("C++"), "cpp")
        self.assertEqual(normalize_language(".cxx"), "cpp")
        self.assertEqual(normalize_language("python3"), "py")
        self.assertEqual(normalize_language("rust"), "rs")
        self.assertEqual(normalize_language("golang"), "go")
        self.assertIsNone(normalize_language("haskell"))

        with tempfile.TemporaryDirectory() as tmpdir:
            prefs_dir = Path(tmpdir) / ".aestra"
            with patch.dict(os.environ, {"AESTRA_HOME": str(prefs_dir)}):
                self.assertIsNone(get_preferred_language())
                saved = set_preferred_language("c++")
                self.assertEqual(saved, "cpp")
                self.assertEqual(get_preferred_language(), "cpp")

    def test_cli_lang_command_sets_and_inspects_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            prefs_dir = Path(tmpdir) / ".aestra"
            with patch.dict(os.environ, {"AESTRA_HOME": str(prefs_dir)}):
                buf_set = io.StringIO()
                with redirect_stdout(buf_set):
                    code = cli_main(["lang", "cpp", "--json"])
                self.assertEqual(code, 0)
                set_data = json.loads(buf_set.getvalue())
                self.assertTrue(set_data["ok"])
                self.assertEqual(set_data["default_language"], "cpp")

                buf_get = io.StringIO()
                with redirect_stdout(buf_get):
                    code2 = cli_main(["lang", "--json"])
                self.assertEqual(code2, 0)
                get_data = json.loads(buf_get.getvalue())
                self.assertEqual(get_data["default_language"], "cpp")
                self.assertIn("py", get_data["supported_languages"])

                buf_bad = io.StringIO()
                with redirect_stdout(buf_bad):
                    bad_code = cli_main(["lang", "invalid_lang", "--json"])
                self.assertEqual(bad_code, 1)
                bad_data = json.loads(buf_bad.getvalue())
                self.assertFalse(bad_data["ok"])

    def test_create_solution_workspace_and_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for lang_key, spec in SUPPORTED_LANGUAGES.items():
                sol_path, cases_dir, created_case = create_solution_workspace(
                    language=lang_key,
                    target_dir=root / lang_key,
                    sample_input="2 3",
                    sample_expected="5",
                )
                self.assertTrue(sol_path.is_file())
                self.assertEqual(sol_path.suffix, spec.extension)
                self.assertTrue(created_case)
                self.assertIsNotNone(cases_dir)
                assert cases_dir is not None
                self.assertEqual((cases_dir / "01.in").read_text(), "2 3\n")
                self.assertEqual((cases_dir / "01.out").read_text(), "5\n")

            with self.assertRaises(FileExistsError):
                create_solution_workspace(language="py", target_dir=root / "py")

    def test_cli_new_inline_code_and_auto_test_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(tmpdir)
            prefs_dir = work_dir / ".aestra_home"
            old_cwd = Path.cwd()
            try:
                os.chdir(work_dir)
                with patch.dict(os.environ, {"AESTRA_HOME": str(prefs_dir)}):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        exit_code = cli_main(
                            [
                                "new",
                                "--lang",
                                "py",
                                "--code",
                                "import sys; print(sum(map(int, sys.stdin.read().split())))",
                                "--sample-in",
                                "10 25",
                                "--sample-out",
                                "35",
                                "--test",
                                "--no-color",
                            ]
                        )
                    self.assertEqual(exit_code, 0)
                    out = buf.getvalue()
                    self.assertIn("[Created]", out)
                    self.assertIn("ALL PASSED", out)
                    self.assertTrue((work_dir / "solution.py").is_file())
                    self.assertTrue((work_dir / "cases" / "01.in").is_file())

                    # Running `aestra test` without a path auto-detects solution.py + cases/
                    buf_auto = io.StringIO()
                    with redirect_stdout(buf_auto):
                        auto_code = cli_main(["test", "--no-color"])
                    self.assertEqual(auto_code, 0)
                    self.assertIn("[Auto-detected]", buf_auto.getvalue())
                    self.assertIn("ALL PASSED", buf_auto.getvalue())
            finally:
                os.chdir(old_cwd)

    def test_missing_path_detection_zero_and_multiple_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(tmpdir)
            prefs_dir = work_dir / ".aestra_home"
            old_cwd = Path.cwd()
            try:
                os.chdir(work_dir)
                with patch.dict(os.environ, {"AESTRA_HOME": str(prefs_dir)}):
                    # 0 candidate files -> friendly hint + JSON error
                    err_buf = io.StringIO()
                    with redirect_stderr(err_buf):
                        code_zero = cli_main(["run"])
                    self.assertEqual(code_zero, 1)
                    self.assertIn("aestra new", err_buf.getvalue())

                    json_buf = io.StringIO()
                    with redirect_stdout(json_buf):
                        code_zero_json = cli_main(["test", "--json"])
                    self.assertEqual(code_zero_json, 1)
                    data_zero = json.loads(json_buf.getvalue())
                    self.assertEqual(data_zero["overall_verdict"], "ERROR")
                    self.assertIn("aestra new", data_zero["error_message"])

                    # Multiple candidate files -> lists candidates clearly
                    (work_dir / "a.py").write_text("print(1)\n", encoding="utf-8")
                    (work_dir / "b.cpp").write_text("int main(){}\n", encoding="utf-8")
                    err_multi = io.StringIO()
                    with redirect_stderr(err_multi):
                        code_multi = cli_main(["run"])
                    self.assertEqual(code_multi, 1)
                    self.assertIn("Multiple source files found", err_multi.getvalue())
                    self.assertIn("a.py", err_multi.getvalue())
                    self.assertIn("b.cpp", err_multi.getvalue())
            finally:
                os.chdir(old_cwd)

    def test_read_multiline_terminal_input_and_interactive_flow(self) -> None:
        lines = iter(["import sys", "print('TERM_OK')", "END"])
        captured = read_multiline_terminal_input(
            "Enter code:",
            input_fn=lambda _p: next(lines),
        )
        self.assertEqual(captured, "import sys\nprint('TERM_OK')\n")

        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(tmpdir)
            prefs_dir = work_dir / ".aestra_home"
            old_cwd = Path.cwd()
            try:
                os.chdir(work_dir)
                with (
                    patch.dict(os.environ, {"AESTRA_HOME": str(prefs_dir)}),
                    patch(
                        "builtins.input",
                        side_effect=[
                            "7",  # New / Paste Code
                            "py",  # Choose Python
                            "",  # Default filename solution.py
                            "1",  # Paste/type in terminal
                            "import sys",
                            "print(int(sys.stdin.read().strip()) * 2)",
                            "END",
                            "y",  # Add sample testcase
                            "21",
                            "END",
                            "42",
                            "END",
                            "1",  # Run Batch Test immediately
                            "0",  # Exit shell
                        ],
                    ),
                ):
                    out_buf = io.StringIO()
                    with redirect_stdout(out_buf):
                        shell_code = cli_main(["interactive", "--no-color"])
                    self.assertEqual(shell_code, 0)
                    out = out_buf.getvalue()
                    self.assertIn("[Created]", out)
                    self.assertIn("ALL PASSED", out)
                    self.assertTrue((work_dir / "solution.py").is_file())
            finally:
                os.chdir(old_cwd)

    def test_interactive_empty_path_auto_detects_or_warns_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(tmpdir)
            prefs_dir = work_dir / ".aestra_home"
            old_cwd = Path.cwd()
            try:
                os.chdir(work_dir)
                with (
                    patch.dict(os.environ, {"AESTRA_HOME": str(prefs_dir)}),
                    patch(
                        "builtins.input",
                        side_effect=[
                            "1",  # Run Solution
                            "",  # User forgets to enter file path
                            "n",  # Decline creating now
                            "0",  # Exit
                        ],
                    ),
                ):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        code = cli_main(["interactive", "--no-color"])
                    self.assertEqual(code, 0)
                    out = buf.getvalue()
                    self.assertIn("[Missing Path]", out)
                    self.assertNotIn("Target '.' is a directory", out)
            finally:
                os.chdir(old_cwd)

    def test_find_candidate_sources_ranking_and_path_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            folder = Path(tmpdir)
            (folder / "zeta.py").write_text("print(1)\n", encoding="utf-8")
            (folder / "main.cpp").write_text("int main(){}\n", encoding="utf-8")
            (folder / "solution.cpp").write_text("int main(){}\n", encoding="utf-8")

            ranked = find_candidate_sources(folder, preferred_lang="cpp")
            self.assertEqual(
                [p.name for p in ranked],
                ["solution.cpp", "main.cpp", "zeta.py"],
            )

            with patch.dict(os.environ, {"PATH": str(folder)}):
                self.assertFalse(is_aestra_discoverable_on_path())


if __name__ == "__main__":
    unittest.main()
