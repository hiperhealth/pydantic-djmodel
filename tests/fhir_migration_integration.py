"""Run the complete FHIR model registry in a fresh Django process."""

from functools import partial
from importlib import invalidate_caches
from pathlib import Path

import django

from django.apps import apps
from django.apps.registry import Apps
from django.conf import settings
from django.core.management import call_command
from django.db import connection, migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.state import ModelState
from django.db.migrations.writer import MigrationWriter

from tests.fhir_models import discover_fhir_models

FHIR_APP = 'fhir_catalog'


def _check_orm_relationships() -> None:
    organization_model = apps.get_model(FHIR_APP, 'Organization')
    patient_model = apps.get_model(FHIR_APP, 'Patient')
    appointment_model = apps.get_model(FHIR_APP, 'Appointment')

    organization = organization_model.objects.create(pydantic_id='org-1')
    patient = patient_model.objects.create(
        pydantic_id='patient-1', managing_organization=organization
    )
    assert (
        patient_model.objects.get(pk=patient.pk).managing_organization
        == organization
    )

    old = appointment_model.objects.create(status='booked', participant=[])
    new = appointment_model.objects.create(status='booked', participant=[])
    new.replaces.add(old)
    reloaded = appointment_model.objects.get(pk=new.pk)
    assert list(reloaded.replaces.all()) == [old]
    assert not old.replaces.exists()

    # Check the constraints in SQLite after applying the real migrations.
    patient_field = patient_model._meta.get_field('managing_organization')
    replaces = appointment_model._meta.get_field('replaces')
    through = replaces.remote_field.through
    with connection.cursor() as cursor:
        patient_constraints = connection.introspection.get_constraints(
            cursor, patient_model._meta.db_table
        )
        assert any(
            item['columns'] == [patient_field.column]
            and item['foreign_key']
            == (
                organization_model._meta.db_table,
                organization_model._meta.pk.column,
            )
            for item in patient_constraints.values()
        )
        join_constraints = connection.introspection.get_constraints(
            cursor, through._meta.db_table
        )
        assert (
            sum(
                item['foreign_key']
                == (
                    appointment_model._meta.db_table,
                    appointment_model._meta.pk.column,
                )
                for item in join_constraints.values()
            )
            == 2
        )


def _configure_fhir_app(*, all_models: bool) -> None:
    package = Path(FHIR_APP)
    migrations_dir = package / 'migrations'
    migrations_dir.mkdir(parents=True)
    (package / '__init__.py').touch()
    (migrations_dir / '__init__.py').touch()
    packages = (
        ['fhir.resources']
        if all_models
        else [
            f'fhir.resources.{module}'
            for module in (
                'appointment',
                'observation',
                'organization',
                'patient',
            )
        ]
    )
    (package / 'models.py').write_text(
        'from pydantic_djmodel.registry import ModelRegistry\n'
        'registry = ModelRegistry()\n'
        f'for package in {packages!r}:\n'
        '    registry.discover(package)\n'
        'generated = registry.build(__name__)\n',
        encoding='utf-8',
    )
    settings.INSTALLED_APPS = [FHIR_APP]
    settings.MIGRATION_MODULES = {}


def _create_tables(
    registry: Apps,
    editor: BaseDatabaseSchemaEditor,
    *,
    app_label: str,
) -> None:
    for model in registry.get_app_config(app_label).get_models():
        editor.create_model(model)


def _drop_tables(
    registry: Apps,
    editor: BaseDatabaseSchemaEditor,
    *,
    app_label: str,
) -> None:
    for model in registry.get_app_config(app_label).get_models():
        editor.delete_model(model)


def _write_initial_migration(app_label: str) -> None:
    # Render the whole registry before creating tables. SQLite permits forward
    # and circular references within the initial migration. This avoids
    # repeatedly rebuilding the graph for individual AddField operations.
    states = [
        ModelState.from_model(model)
        for model in apps.get_app_config(app_label).get_models()
    ]
    migration = migrations.Migration('0001_initial', app_label)
    migration.initial = True
    migration.operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(state.name, list(state.fields.items()))
                for state in states
            ]
        ),
        migrations.RunPython(
            partial(_create_tables, app_label=app_label),
            partial(_drop_tables, app_label=app_label),
        ),
    ]
    writer = MigrationWriter(migration)
    Path(writer.path).write_text(writer.as_string(), encoding='utf-8')


def main(*, all_models: bool) -> None:
    """Migrate the complete graph or exercise standard initial detection."""
    _configure_fhir_app(all_models=all_models)
    django.setup()
    live_models = list(apps.get_app_config(FHIR_APP).get_models())
    if all_models:
        assert len(live_models) == len(discover_fhir_models())
    else:
        assert {model.__name__ for model in live_models} >= {
            'Appointment',
            'Observation',
            'Organization',
            'Patient',
        }

    call_command('check')
    if all_models:
        _write_initial_migration(FHIR_APP)
        invalidate_caches()
    else:
        call_command('makemigrations', FHIR_APP, verbosity=0)
    call_command('migrate', verbosity=0)
    call_command(
        'makemigrations', FHIR_APP, check=True, dry_run=True, verbosity=0
    )

    executor = MigrationExecutor(connection)
    assert not executor.migration_plan(executor.loader.graph.leaf_nodes())
    migrated = executor.loader.project_state().apps
    tables = set(connection.introspection.table_names())
    count = 0
    for live_model in live_models:
        model = migrated.get_model(FHIR_APP, live_model.__name__)
        assert model._meta.db_table in tables
        for live_field in live_model._meta.get_fields():
            if isinstance(
                live_field, (models.ForeignKey, models.ManyToManyField)
            ):
                field = model._meta.get_field(live_field.name)
                assert (
                    field.related_model._meta.label
                    == live_field.related_model._meta.label
                )
                assert field.many_to_many == live_field.many_to_many
                if isinstance(field, models.ManyToManyField):
                    assert field.remote_field.through._meta.db_table in tables
                count += 1

    if all_models:
        assert count > 1000
        for prefix in ('R4B', 'STU3'):
            patient = migrated.get_model(FHIR_APP, f'{prefix}Patient')
            organization = migrated.get_model(
                FHIR_APP, f'{prefix}Organization'
            )
            field = patient._meta.get_field('managing_organization')
            assert field.related_model is organization

    observation = migrated.get_model(FHIR_APP, 'Observation')
    assert isinstance(observation._meta.get_field('subject'), models.JSONField)
    assert isinstance(
        observation._meta.get_field('instantiates_canonical'), models.CharField
    )
    _check_orm_relationships()
    print(
        f'Migrated {len(live_models)} FHIR models with {count} relationships.'
    )
