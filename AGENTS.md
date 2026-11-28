# pydantic-djmodel Contributor Guide

## Project boundaries

- The package converts Pydantic v2 schemas into Django ORM model classes.
  The consuming project owns Django settings, app startup, and migrations.
- Keep imports free of Django setup and import-path side effects. Preserve the
  supported behavior of `pydantic_djmodel.core.pydantic_to_django` unless the
  task explicitly changes it.
- Keep Pydantic validation and Django storage semantics explicit. Review the
  migration impact of changes to generated names, nullability, or defaults.

## Repository map

| Path | Purpose |
| --- | --- |
| `src/pydantic_djmodel/core.py` | Model factory and field mapping |
| `tests/` | Django fixture app, field mapping tests, and SQLite integration |
| `docs/installation.md` | Downstream installation, usage, and upgrade guidance |
| `docs/contributing.md` | Development and release workflow |
| `pyproject.toml`, `poetry.lock` | Package metadata, dependencies, and tool configuration |
| `conda/`, `.github/workflows/` | Development and release environments and CI |

## Development workflow

Use Conda for environments and Poetry for dependency management and package
builds. Activate the project environment before installing. Install into that
environment and call the tools directly.

```bash
conda env create --file conda/dev.yaml
conda activate pydantic-djmodel
POETRY_VIRTUALENVS_CREATE=false poetry install
pytest
pre-commit run --all-files
```

Reuse the environment if it already exists. Use `poetry lock` for dependency
changes and `poetry check --lock` to verify the result. Follow the existing Ruff
and NumPy-style docstring settings in `pyproject.toml`.

Keep each change focused on the requested result. Inspect the working tree,
affected callers, and existing tests first. Extend coverage where it can catch
a distinct regression. Run the smallest relevant checks first and report their
actual outcomes.

For a new pull request, start from `hiperhealth/pydantic-djmodel`'s `main` and
push a topic branch to `xmnlab/pydantic-djmodel`. Open the PR against upstream
`main`. When updating an existing PR, work on its fork branch.

## Repository skills

| Task | Skill |
| --- | --- |
| Scope a fix or feature | [minimal-change](.agents/skills/minimal-change/SKILL.md) |
| Change generated Django models | [django-model-conversion](.agents/skills/django-model-conversion/SKILL.md) |
| Verify behavior, migrations, or an installed wheel | [testing-standards](.agents/skills/testing-standards/SKILL.md) |
| Diagnose GitHub Actions failures | [ci-debug](.agents/skills/ci-debug/SKILL.md) |
| Open or update a pull request | [open-pr](.agents/skills/open-pr/SKILL.md) |
| Check package or release readiness | [release-check](.agents/skills/release-check/SKILL.md) |
