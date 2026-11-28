---
name: release-check
description: Verify pydantic-djmodel packaging and release readiness. Use for distribution metadata, version changes, wheel verification, release workflow review, or PyPI preparation.
---

# Check release readiness

1. Read the current version in `pyproject.toml`, its fallback in
   `src/pydantic_djmodel/__init__.py`, and the release notes in
   `docs/changelog.md`. Confirm they describe the same release.
2. Run `poetry check --lock` and `poetry build` in an active Conda
   environment. Check the wheel and source distribution with
   `twine check --strict dist/*` before installing the locked development
   dependencies when using the Conda-provided Twine. Follow the build order
   in the current CI workflow.
3. Install and test the wheel in a clean Conda environment. For details, use
   [testing-standards](../testing-standards/SKILL.md).
4. Inspect the release workflow at the proposed commit. Verify its trigger,
   upstream and version checks, package artifacts, and publish permissions.
   Report a PR build separately from a verified PyPI upload.
5. Record the exact commit, version, and checks. Perform live release actions
   only as requested.
