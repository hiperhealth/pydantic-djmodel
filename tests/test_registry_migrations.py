"""Verify schema changes across fresh Django startups and migrations."""

import os
import subprocess
import sys

from pathlib import Path


def test_registry_detects_schema_changes(tmp_path: Path) -> None:
    """Migrate changed schemas and FHIR relationships over existing data."""
    app = tmp_path / 'clinical_records'
    migrations_dir = app / 'migrations'
    migrations_dir.mkdir(parents=True)
    (app / '__init__.py').touch()
    (migrations_dir / '__init__.py').touch()
    (tmp_path / 'clinical_settings.py').write_text(
        'import os\n'
        'from tests.settings import DATABASES, DEFAULT_AUTO_FIELD\n'
        'from tests.settings import SECRET_KEY\n'
        "INSTALLED_APPS = ['clinical_records']\n"
        'MIGRATION_MODULES = {}\n'
        "DATABASES['default']['NAME'] = os.environ['CLINICAL_DATABASE']\n",
        encoding='utf-8',
    )
    models_module = app / 'models.py'
    models_source = (
        'from pydantic_djmodel.registry import ModelRegistry\n'
        "registry = ModelRegistry().discover('fhir.resources.patient')\n"
    )
    build_models = 'generated = registry.build(__name__)\n'
    models_module.write_text(
        models_source
        + "registry.discover('clinical_schemas')\n"
        + build_models,
        encoding='utf-8',
    )
    schema_module = tmp_path / 'clinical_schemas.py'
    schema_source = (
        'from pydantic import BaseModel, Field\n'
        'from fhir.resources.patient import Patient\n'
        'from fhir.resources.organization import Organization\n'
        'class LegacyTag(BaseModel):\n'
        '    label: str\n'
        'class ClinicalNote(BaseModel):\n'
        '    patient: Patient\n'
    )
    schema_module.write_text(
        schema_source
        + '    summary: str\n'
        + '    legacy_code: int | None = None\n'
        + '    backup: Patient | None = None\n',
        encoding='utf-8',
    )

    def run(script: str, *, database: str = 'clinical.sqlite3') -> None:
        env = os.environ.copy()
        env['DJANGO_SETTINGS_MODULE'] = 'clinical_settings'
        env['CLINICAL_DATABASE'] = database
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        paths = [str(Path(__file__).resolve().parents[1])]
        if env.get('PYTHONPATH'):
            paths.append(env['PYTHONPATH'])
        env['PYTHONPATH'] = os.pathsep.join(paths)
        setup = """
import django
django.setup()
from django.apps import apps
from django.core.management import call_command
from django.db import connection, migrations, models
from django.db.migrations.executor import MigrationExecutor

app_label = 'clinical_records'
Patient = apps.get_model(app_label, 'Patient')
Note = apps.get_model(app_label, 'ClinicalNote')

def make_migrations(**options):
    call_command(
        'makemigrations', app_label, interactive=False, verbosity=0, **options
    )
"""
        subprocess.run(
            [sys.executable, '-c', setup + script],
            cwd=tmp_path,
            env=env,
            check=True,
        )

    run("""
call_command('check')
make_migrations()
call_command('migrate', verbosity=0)
make_migrations(check=True, dry_run=True)
field = Patient._meta.get_field('managing_organization')
assert isinstance(field, models.JSONField)
patient = Patient.objects.create(pydantic_id='patient-1')
Note.objects.create(patient=patient, summary='Existing record', legacy_code=7)
""")

    models_module.write_text(
        models_source
        + "registry.discover('clinical_schemas', exclude='LegacyTag')\n"
        + "registry.discover('fhir.resources.organization')\n"
        + build_models,
        encoding='utf-8',
    )
    updated_schema = (
        schema_source
        + '    summary: str | None = None\n'
        + '    category: str | None = None\n'
        + '    backup: Organization | None = None\n'
        + '    reviewers: list[Organization] | None = None\n'
    )
    schema_module.write_text(updated_schema, encoding='utf-8')

    run("""
Organization = apps.get_model(app_label, 'Organization')
try:
    make_migrations(check=True, dry_run=True)
except SystemExit as error:
    assert error.code == 1
else:
    raise AssertionError('Django missed changes to the generated models')

make_migrations(name='schema_update')
loader = MigrationExecutor(connection).loader
update, = loader.graph.leaf_nodes(app_label)
assert update == (app_label, '0002_schema_update')
migration = loader.get_migration(*update)
previous = loader.project_state(migration.dependencies).apps
before = previous.get_model(app_label, 'Patient')
assert isinstance(
    before._meta.get_field('managing_organization'), models.JSONField
)
operations = migration.operations
assert any(
    isinstance(op, migrations.CreateModel) and op.name == 'Organization'
    for op in operations
)
assert any(
    isinstance(op, migrations.DeleteModel) and op.name == 'LegacyTag'
    for op in operations
)
changes = {
    (type(op), op.model_name, op.name)
    for op in operations if hasattr(op, 'model_name')
}
assert changes >= {
    (migrations.AlterField, 'patient', 'managing_organization'),
    (migrations.AlterField, 'clinicalnote', 'summary'),
    (migrations.AlterField, 'clinicalnote', 'backup'),
    (migrations.RemoveField, 'clinicalnote', 'legacy_code'),
    (migrations.AddField, 'clinicalnote', 'category'),
    (migrations.AddField, 'clinicalnote', 'reviewers'),
}

call_command('migrate', verbosity=0)
make_migrations(check=True, dry_run=True)
assert not MigrationExecutor(connection).migration_plan([update])
tables = connection.introspection.table_names()
assert 'clinical_records_legacytag' not in tables
with connection.cursor() as cursor:
    for model, column in (
        (Patient, 'managing_organization_id'), (Note, 'backup_id')
    ):
        keys = connection.introspection.get_relations(
            cursor, model._meta.db_table
        )
        assert keys[column][:2] == ('id', Organization._meta.db_table)
    through = Note.reviewers.through
    keys = connection.introspection.get_relations(
        cursor, through._meta.db_table
    )
    assert {target[1] for target in keys.values()} == {
        Note._meta.db_table, Organization._meta.db_table
    }
note = Note.objects.get(summary='Existing record')
assert note.patient.pydantic_id == 'patient-1'
assert note.patient.managing_organization is None
assert note.category is None

organization = Organization.objects.create(pk=500, pydantic_id='org-1')
Patient.objects.filter(pk=note.patient_id).update(
    managing_organization=organization
)
note.summary = None
note.backup = organization
note.save()
note.reviewers.add(organization)
note.refresh_from_db()
assert note.summary is None
assert note.patient.managing_organization == organization
assert note.backup == organization
assert list(note.reviewers.all()) == [organization]
""")

    schema_module.write_text(
        updated_schema.replace(
            'summary: str | None = None',
            'summary: str | None = Field(default=None, min_length=1)',
        ),
        encoding='utf-8',
    )
    run(
        """
call_command('migrate', verbosity=0)
make_migrations(check=True, dry_run=True)
assert Note.objects.count() == 0
""",
        database='clean.sqlite3',
    )
