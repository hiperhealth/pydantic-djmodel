"""Exercise the generated Django models in SQLite."""

from __future__ import annotations

import os
import subprocess
import sys

from pathlib import Path

from pydantic_djmodel.compiler import GenerationConfig, generate_django_module

FIXTURES = Path(__file__).parent / 'fixtures'
sys.path.insert(0, str(FIXTURES))
from sample_schema import Sample  # noqa: E402


def test_generated_django_checks_migrations_and_database_round_trips(
    tmp_path: Path,
) -> None:
    """Generated django checks migrations and database round trips."""
    app = tmp_path / 'generated_app'
    app.mkdir()
    (app / '__init__.py').touch()
    (app / 'migrations').mkdir()
    (app / 'migrations' / '__init__.py').touch()
    generated = generate_django_module(
        [Sample],
        GenerationConfig(
            'generated_app.models',
            app_label='generated_app',
            mapping_profile='preserve',
        ),
    )
    generated.write(app / 'models.py', app / 'manifest.json')
    env = {
        **os.environ,
        'PYTHONPATH': os.pathsep.join(
            [
                str(tmp_path),
                str(FIXTURES.resolve()),
                os.environ.get('PYTHONPATH', ''),
            ]
        ),
    }
    env.pop('DJANGO_SETTINGS_MODULE', None)
    result = subprocess.run(
        [sys.executable, str((FIXTURES / 'runtime_checks.py').resolve())],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"round_trips": 25' in result.stdout
    assert (app / 'migrations' / '0001_initial.py').is_file()
