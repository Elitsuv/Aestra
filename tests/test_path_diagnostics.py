from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from src.cli import main as cli_main
from src.path_diagnostics import (
    _find_all_aestra_on_path,
    analyze_path_state,
    normalize_path_entry,
    split_path_entries,
)


class PathDiagnosticsTests(unittest.TestCase):
    def test_split_and_normalize_path_entries(self) -> None:
        entries = split_path_entries(
            ' "C:\\Program Files\\Aestra\\" ; ; C:\\Python313\\Scripts\\ ',
            pathsep=";",
        )
        self.assertEqual(
            entries,
            ["C:\\Program Files\\Aestra\\", "C:\\Python313\\Scripts\\"],
        )
        self.assertEqual(
            normalize_path_entry("C:\\Program Files\\Aestra\\", platform_name="win32"),
            r"c:\program files\aestra",
        )
        self.assertEqual(
            normalize_path_entry("/usr/local/bin/", platform_name="linux"),
            "/usr/local/bin",
        )

    def test_clean_pass_single_install(self) -> None:
        scripts = r"C:\Python313\Scripts"
        report = analyze_path_state(
            process_path=rf"C:\Windows\System32;{scripts}",
            scripts_dir=scripts,
            user_scripts_dir=r"C:\Users\dev\AppData\Roaming\Python\Python313\Scripts",
            registry_user_path=scripts,
            registry_machine_path=r"C:\Windows\System32",
            discovered_executables=[rf"{scripts}\aestra.exe"],
            existing_dirs={r"C:\Windows\System32", scripts},
            aestra_in_scripts=True,
            platform_name="win32",
            pathsep=";",
        )
        self.assertEqual(report.status, "PASS")
        self.assertEqual(report.issues, [])
        self.assertFalse(report.restart_required)
        self.assertEqual(report.active_executable, rf"{scripts}\aestra.exe")

    def test_stale_terminal_path_detected(self) -> None:
        msi_dir = r"C:\Program Files\Aestra"
        report = analyze_path_state(
            process_path=r"C:\Windows\System32",
            scripts_dir=r"C:\Python313\Scripts",
            registry_user_path=msi_dir,
            discovered_executables=[],
            existing_dirs={r"C:\Windows\System32", msi_dir},
            platform_name="win32",
            pathsep=";",
        )
        self.assertEqual(report.status, "FAIL")
        self.assertTrue(report.restart_required)
        codes = {i.code for i in report.issues}
        self.assertIn("STALE_TERMINAL_PATH", codes)
        stale_issue = next(i for i in report.issues if i.code == "STALE_TERMINAL_PATH")
        self.assertIn("reopen your terminal", stale_issue.recovery.lower())

    def test_pip_user_scripts_missing_from_path(self) -> None:
        user_scripts = r"C:\Users\dev\AppData\Roaming\Python\Python313\Scripts"
        report = analyze_path_state(
            process_path=r"C:\Windows\System32",
            scripts_dir=r"C:\Python313\Scripts",
            user_scripts_dir=user_scripts,
            discovered_executables=[],
            existing_dirs={r"C:\Windows\System32", user_scripts},
            aestra_in_user_scripts=True,
            platform_name="win32",
            pathsep=";",
        )
        self.assertEqual(report.status, "FAIL")
        codes = {i.code for i in report.issues}
        self.assertIn("PIP_USER_SCRIPTS_MISSING", codes)
        issue = next(i for i in report.issues if i.code == "PIP_USER_SCRIPTS_MISSING")
        self.assertIn(user_scripts, issue.recovery)

    def test_scripts_dir_and_generic_not_on_path(self) -> None:
        scripts = r"C:\venv\Scripts"
        report_scripts = analyze_path_state(
            process_path=r"C:\Windows\System32",
            scripts_dir=scripts,
            discovered_executables=[],
            existing_dirs={r"C:\Windows\System32", scripts},
            aestra_in_scripts=True,
            platform_name="win32",
            pathsep=";",
        )
        self.assertEqual(report_scripts.status, "FAIL")
        self.assertEqual(report_scripts.issues[0].code, "SCRIPTS_DIR_NOT_ON_PATH")

        report_generic = analyze_path_state(
            process_path="/usr/bin",
            scripts_dir="/opt/venv/bin",
            discovered_executables=[],
            existing_dirs={"/usr/bin"},
            aestra_in_scripts=False,
            platform_name="linux",
            pathsep=":",
        )
        self.assertEqual(report_generic.status, "FAIL")
        self.assertEqual(report_generic.issues[0].code, "AESTRA_NOT_ON_PATH")

    def test_stale_entry_and_multiple_installs(self) -> None:
        old_msi = r"C:\Old\Aestra"
        msi_dir = r"C:\Program Files\Aestra"
        pip_dir = r"C:\Python313\Scripts"
        report = analyze_path_state(
            process_path=f"{old_msi};{msi_dir};{pip_dir}",
            scripts_dir=pip_dir,
            discovered_executables=[rf"{msi_dir}\aestra.bat", rf"{pip_dir}\aestra.exe"],
            existing_dirs={msi_dir, pip_dir},
            platform_name="win32",
            pathsep=";",
        )
        self.assertEqual(report.status, "WARN")
        codes = {i.code for i in report.issues}
        self.assertIn("STALE_PATH_ENTRY", codes)
        self.assertIn("MULTIPLE_INSTALLS", codes)
        multi = next(i for i in report.issues if i.code == "MULTIPLE_INSTALLS")
        self.assertIn(rf"{msi_dir}\aestra.bat", multi.summary)

    def test_find_all_aestra_ignores_cwd_when_not_on_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_like = Path(tmpdir)
            exe_name = "aestra.bat" if sys.platform == "win32" else "aestra"
            (repo_like / exe_name).write_text("echo ok", encoding="utf-8")

            other_dir = repo_like / "bin_on_path"
            other_dir.mkdir()
            with patch("src.path_diagnostics.Path.cwd", return_value=repo_like):
                found = _find_all_aestra_on_path(str(other_dir))
            self.assertEqual(found, [])

    def test_doctor_cli_json_and_does_not_mutate_path(self) -> None:
        before_path = os.environ.get("PATH")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["doctor", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(os.environ.get("PATH"), before_path)
        payload = json.loads(buf.getvalue())
        self.assertIn("path_diagnostics", payload)
        self.assertIn(payload["path_diagnostics"]["status"], ("PASS", "WARN", "FAIL"))

    def test_doctor_human_output_prints_recovery_hints(self) -> None:
        from src.path_diagnostics import PathDiagnosisReport, PathIssue

        fake_report = PathDiagnosisReport(
            status="FAIL",
            active_executable=None,
            all_executables=[],
            scripts_dir=r"C:\Python313\Scripts",
            user_scripts_dir=None,
            restart_required=False,
            issues=[
                PathIssue(
                    code="AESTRA_NOT_ON_PATH",
                    severity="FAIL",
                    summary="`aestra` executable was not found on PATH.",
                    why="Shell cannot resolve aestra.",
                    recovery="Add C:\\Python313\\Scripts to PATH.",
                )
            ],
        )
        buf = io.StringIO()
        with (
            patch("src.cli.collect_path_diagnosis", return_value=fake_report),
            redirect_stdout(buf),
        ):
            code = cli_main(["doctor", "--no-color"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertNotIn("\033[", out)
        self.assertIn("PATH Status : FAIL", out)
        self.assertIn("Why : Shell cannot resolve aestra.", out)
        self.assertIn("Fix : Add C:\\Python313\\Scripts to PATH.", out)

    def test_python_module_entrypoint_doctor(self) -> None:
        res = subprocess.run(
            [sys.executable, "-m", "src", "doctor", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertIn("path_diagnostics", data)


if __name__ == "__main__":
    unittest.main()
