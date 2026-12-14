from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SEMVER_TRIPLET_RE = re.compile(r"^\d+\.\d+\.\d+$")


def read_pyproject_version(repo_root: Path = REPO_ROOT) -> str:
    """Reads the canonical package version from pyproject.toml."""
    content = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(
        r'^\[project\]\s*(?:.*\n)*?version\s*=\s*"([^"]+)"',
        content,
        flags=re.MULTILINE,
    )
    if not match:
        raise ValueError("Could not locate [project].version in pyproject.toml")
    return match.group(1).strip()


def read_cargo_version(repo_root: Path = REPO_ROOT) -> str:
    """Reads [package].version from Cargo.toml."""
    content = (repo_root / "Cargo.toml").read_text(encoding="utf-8")
    match = re.search(
        r'^\[package\]\s*(?:.*\n)*?version\s*=\s*"([^"]+)"',
        content,
        flags=re.MULTILINE,
    )
    if not match:
        raise ValueError("Could not locate [package].version in Cargo.toml")
    return match.group(1).strip()


def read_wxs_version(repo_root: Path = REPO_ROOT) -> str:
    """Reads the default ProductVersion (or Package Version) from scripts/aestra.wxs."""
    content = (repo_root / "scripts" / "aestra.wxs").read_text(encoding="utf-8")
    define_match = re.search(
        r'<\?define\s+ProductVersion\s*=\s*"([^"]+)"\s*\?>',
        content,
    )
    if define_match:
        return define_match.group(1).strip()

    pkg_match = re.search(r'<Package\b[^>]*\bVersion="([^"]+)"', content)
    if pkg_match:
        return pkg_match.group(1).strip()
    raise ValueError(
        "Could not locate ProductVersion or Package Version in scripts/aestra.wxs"
    )


def find_unlisted_wxs_modules(repo_root: Path = REPO_ROOT) -> list[str]:
    """Returns any src/*.py files not packaged by scripts/aestra.wxs."""
    wxs_text = (repo_root / "scripts" / "aestra.wxs").read_text(encoding="utf-8")
    missing: list[str] = []
    for py_file in sorted((repo_root / "src").glob("*.py")):
        rel_win = f"src\\{py_file.name}"
        rel_posix = f"src/{py_file.name}"
        if rel_win not in wxs_text and rel_posix not in wxs_text:
            missing.append(py_file.name)
    return missing


def verify_version_sync(
    repo_root: Path = REPO_ROOT, expected_tag: str | None = None
) -> list[str]:
    """Validates version synchronization and MSI packaging completeness."""
    errors: list[str] = []
    py_ver = read_pyproject_version(repo_root)
    cargo_ver = read_cargo_version(repo_root)
    wxs_ver = read_wxs_version(repo_root)

    if not SEMVER_TRIPLET_RE.match(py_ver):
        errors.append(
            f"pyproject.toml version '{py_ver}' must be strict numeric X.Y.Z for MSI compatibility."
        )

    if cargo_ver != py_ver:
        errors.append(
            f"Cargo.toml version ({cargo_ver}) does not match pyproject.toml ({py_ver})."
        )

    if wxs_ver != py_ver:
        errors.append(
            f"scripts/aestra.wxs ProductVersion ({wxs_ver}) does not match pyproject.toml ({py_ver})."
        )

    if expected_tag:
        clean_tag = expected_tag.strip().lstrip("v")
        if clean_tag != py_ver:
            errors.append(
                f"Release tag '{expected_tag}' ({clean_tag}) does not match pyproject.toml ({py_ver})."
            )

    missing_wxs = find_unlisted_wxs_modules(repo_root)
    if missing_wxs:
        errors.append(
            "scripts/aestra.wxs is missing src/ modules: " + ", ".join(missing_wxs)
        )

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Aestra versions and MSI file manifest are in sync."
    )
    parser.add_argument(
        "--verify-tag",
        default=None,
        help="Optional release tag (e.g. v1.1.2) to validate against manifests.",
    )
    args = parser.parse_args(argv)

    errors = verify_version_sync(REPO_ROOT, expected_tag=args.verify_tag)
    if errors:
        for err in errors:
            print(f"error: {err}", file=sys.stderr)
        return 1

    ver = read_pyproject_version(REPO_ROOT)
    print(f"OK: versions and MSI manifest are in sync at {ver}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
