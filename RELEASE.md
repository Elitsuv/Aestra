# Release Process & Checklist

This document defines the repeatable, verified release workflow for Aestra across Python (`pyproject.toml`), Rust (`Cargo.toml`), Windows MSI (`scripts/aestra.wxs`), PyPI, and `winget`.

---

## Version Sync Rules (Single Source of Truth)

- **Canonical version**: `version` in `pyproject.toml`.
- **Synced targets**:
  - `pyproject.toml` (`[project].version`)
  - `Cargo.toml` (`[package].version`)
  - `scripts/aestra.wxs` (default `ProductVersion` preprocessor variable)
  - `scripts/build_msi.ps1` (reads `pyproject.toml` dynamically when `-Version` is omitted)
  - `src/cli.py` (`VERSION` reads `pyproject.toml` / `importlib.metadata` dynamically)
- **Format constraint**: Always use strict `MAJOR.MINOR.PATCH` numeric versions (e.g., `1.1.3` or `0.2.1`) without pre-release suffixes in MSI `ProductVersion`, because Windows Installer `MajorUpgrade` compares numeric triplets.
- **Automated check**:
  ```bash
  python scripts/check_version_sync.py
  ```

> [!IMPORTANT]
> **Version Baseline Note (`1.1.2` vs `v0.2.x` roadmap):**
> The repository, PyPI/package manifests, and tag `v1.1.2` are currently at `1.1.2`. Windows Installer `MajorUpgrade` enforces strictly increasing numeric versions (`0.2.1 < 1.1.2` will trigger `DowngradeErrorMessage`). Before cutting a `0.2.x` MSI intended to replace `1.1.2` in-place, either continue incrementing from `1.1.2` (e.g. `1.1.3`) or coordinate a new `UpgradeCode` / clean uninstall step for existing `1.1.2` installs.

---

## 1. Pre-Release Gate

- [ ] All milestone issues are closed or explicitly deferred to the next milestone.
- [ ] Zero open `priority: p0-critical` issues targeting the release.
- [ ] CI is green on `main` across both `ubuntu-latest` and `windows-latest`:
  - `ruff check .`
  - `ruff format --check .`
  - `mypy src/`
  - `python -m tests.test`
  - `python scripts/check_version_sync.py`
  - `cargo fmt --all -- --check`
  - `cargo clippy --all-targets --all-features -- -D warnings`
  - `cargo test --all`

---

## 2. Version Bump & Changelog PR

1. Create a release prep branch: `chore/release-X.Y.Z`.
2. Update `version` in:
   - `pyproject.toml`
   - `Cargo.toml`
   - `scripts/aestra.wxs` (`ProductVersion` default)
3. Update `CHANGELOG.md`:
   - Move items from `[Unreleased]` under `## [X.Y.Z] - YYYY-MM-DD`.
   - Group entries under `Added`, `Changed`, and `Fixed` (Keep a Changelog format), referencing merged PRs/issues.
4. Verify everything stays synced and passes locally:
   ```bash
   python scripts/check_version_sync.py
   ruff check .
   ruff format --check .
   mypy src/
   python -m tests.test
   ```
5. Open the release PR, get CI green, and merge into `main`.

---

## 3. Tagging & Automated Artifact Build

Only tag **after** the release prep PR is merged to `main`:

```bash
git checkout main
git pull origin main
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
```

Pushing `vX.Y.Z` triggers `.github/workflows/release.yml`, which:
1. Verifies tag-to-manifest version sync.
2. Builds `Aestra-Setup-X.Y.Z.msi` and `Aestra-Setup.msi` on `windows-latest`.
3. Builds source distribution and wheels (`maturin sdist` / `maturin build --release`).
4. Publishes the GitHub Release with attached artifacts.

---

## 4. Package Publishing (PyPI & winget)

- **PyPI**: Upload verified `sdist` and wheels (`twine upload dist/*.whl dist/*.tar.gz` or trusted publishing).
- **winget**: Submit the updated manifest PR to `microsoft/winget-pkgs` pointing to the published GitHub Release MSI URL and SHA-256 hash. Submit early because `winget` review latency is outside maintainer control.

---

## 5. Clean-VM Smoke Test Matrix

Before announcing a release, verify on clean Windows 10/11 VMs (and a fresh Python venv):

- [ ] Fresh `venv`: `pip install aestra==X.Y.Z`, run `aestra doctor` and `aestra test` on `examples/quickstart/solution.py`.
- [ ] Fresh MSI install (`Aestra-Setup-X.Y.Z.msi`): verify `aestra doctor` passes `PATH Status : PASS` in a new terminal.
- [ ] MSI upgrade over previous release: verify single Programs & Features entry, single `PATH` entry, working Start Menu / Desktop shortcuts.
- [ ] MSI uninstall: verify no leftover shortcuts or stale `PATH` entries.

---

## 6. Rollback Plan

If a critical regression is discovered immediately after publishing:

1. **PyPI**: Yank (do not delete) the broken `X.Y.Z` version on PyPI so new installs resolve to the prior stable version.
2. **GitHub Releases / MSI**: Mark the broken GitHub Release as pre-release or update the release notes with a warning while keeping the previous stable `Aestra-Setup-<prev>.msi` downloadable.
3. **Hotfix**: Branch from the last good release tag (`git checkout -b fix/hotfix-X.Y.Z+1 v<prev>`), fix the regression, run the full checklist, and ship `vX.Y.(Z+1)`.
