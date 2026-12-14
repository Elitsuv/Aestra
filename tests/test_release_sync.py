from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.check_version_sync import (
    REPO_ROOT,
    read_pyproject_version,
    verify_version_sync,
)
from src.cli import VERSION as CLI_VERSION


class ReleaseSyncTests(unittest.TestCase):
    def test_repo_versions_and_wxs_manifest_in_sync(self) -> None:
        errors = verify_version_sync(REPO_ROOT)
        self.assertEqual(errors, [])
        self.assertEqual(CLI_VERSION, read_pyproject_version(REPO_ROOT))

    def test_verify_version_sync_detects_drift_and_missing_wxs_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "src").mkdir()
            (root / "scripts").mkdir()
            (root / "src" / "__init__.py").write_text("", encoding="utf-8")
            (root / "src" / "extra_mod.py").write_text("", encoding="utf-8")

            (root / "pyproject.toml").write_text(
                '[project]\nname = "aestra"\nversion = "0.2.1"\n',
                encoding="utf-8",
            )
            (root / "Cargo.toml").write_text(
                '[package]\nname = "aestra_core"\nversion = "0.2.0"\n',
                encoding="utf-8",
            )
            (root / "scripts" / "aestra.wxs").write_text(
                '<Wix>\n<?define ProductVersion = "0.2.0" ?>\n'
                '<File Source="src\\__init__.py" />\n</Wix>\n',
                encoding="utf-8",
            )

            errors = verify_version_sync(root, expected_tag="v0.2.2")
            joined = "\n".join(errors)
            self.assertIn("Cargo.toml version", joined)
            self.assertIn("scripts/aestra.wxs ProductVersion", joined)
            self.assertIn("Release tag", joined)
            self.assertIn("extra_mod.py", joined)

    def test_release_and_changelog_docs_exist(self) -> None:
        self.assertTrue((REPO_ROOT / "RELEASE.md").is_file())
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [Unreleased]", changelog)
        self.assertIn("Keep a Changelog", changelog)


if __name__ == "__main__":
    unittest.main()
