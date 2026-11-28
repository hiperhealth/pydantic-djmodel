---
name: ci-debug
description: Diagnose pydantic-djmodel GitHub Actions failures in Conda, Poetry, lint, pytest, documentation, or distribution checks. Use when a run fails or a local result differs from CI.
---

# Diagnose a failing run

1. Identify the PR commit, workflow, job, and first error in the failing step.
   Read the workflow and environment definition from that commit.
2. Confirm which Conda environment was active, its Python and dependency
   versions, and which executable the shell found. For example, check
   `command -v poetry pytest pre-commit twine` in the failing environment.
3. For install failures, compare `pyproject.toml` with `poetry.lock` and run
   `poetry check --lock`. For test discovery failures, check the pytest
   settings and plugin loaded in the failing environment. Check whether the job
   used the Poetry development install or a fresh wheel install.
4. Reproduce the first failure with the closest existing command. Compare with
   the upstream base when the failure could predate the branch. Keep the fix
   focused on the failing boundary.
5. Verify the fix on the updated commit. Report the failing step, evidence,
   change, and checks that passed or still need to run.
