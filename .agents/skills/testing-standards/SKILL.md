---
name: testing-standards
description: Verify pydantic-djmodel with targeted pytest, SQLite migrations, and installed-wheel checks. Use when testing converter changes, compatibility, or downstream installation.
---

# Verify the relevant boundary

- Start with `pytest -q tests/test_main.py` or the relevant test node in the
  active Conda development environment. Read the test configuration in
  `pyproject.toml`.
- Reuse the small Django app in `tests/models.py` and `tests/settings.py` for
  model discovery and field mapping. Use temporary migrations and a temporary
  SQLite database for integration checks.
- For a storage contract change, check field metadata and verify a representative
  ORM round trip after generating and applying migrations. Test separate cases
  when they expose different failure paths, such as nullable types or independent
  mutable defaults.
- For package metadata, imports, or dependency changes, build with `poetry build`.
  Install the resulting wheel with `pip install` in a clean Conda environment.
  Run `pytest` with the test dependencies installed and verify that the
  package import resolves from the installed distribution.
- Read the current compatibility matrix in `.github/workflows/main.yaml`.
  Report the environments actually exercised and the checks still pending.
