"""Run the complete FHIR model registry in a fresh Django process."""

from functools import partial
from importlib import import_module, invalidate_caches
from pathlib import Path
from types import UnionType
from typing import Union, get_args, get_origin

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
from pydantic import BaseModel
from pydantic_djmodel.core import camel_to_snake, pydantic_to_django

from tests.fhir_models import discover_fhir_models, fhir_field_names, schema_id

FHIR_PACKAGES = {
    'R5': 'fhir.resources',
    'R4B': 'fhir.resources.R4B',
    'STU3': 'fhir.resources.STU3',
}


def _schemas_by_release(
    schemas: list[type[BaseModel]],
) -> dict[str, dict[str, type[BaseModel]]]:
    releases: dict[str, dict[str, type[BaseModel]]] = {
        release: {} for release in FHIR_PACKAGES
    }
    for schema in schemas:
        package = schema_id(schema).partition('.')[0]
        release = package if package in FHIR_PACKAGES else 'R5'
        registry = releases[release]
        assert schema.__name__ not in registry, schema
        registry[schema.__name__] = schema
    assert all(releases.values())
    return releases


def _reference_fields(
    schema: type[BaseModel],
    reference_type: type,
    targets: dict[str, str],
) -> dict[str, models.Field]:
    fields: dict[str, models.Field] = {}
    for name, field in schema.model_fields.items():
        metadata = field.json_schema_extra
        if not isinstance(metadata, dict):
            continue
        target_types = metadata.get('enum_reference_types')
        if not isinstance(target_types, list) or len(target_types) != 1:
            continue
        target_name = target_types[0]
        if not isinstance(target_name, str) or target_name not in targets:
            continue

        annotation: object = field.annotation
        if get_origin(annotation) in (Union, UnionType):
            members = tuple(
                arg for arg in get_args(annotation) if arg is not type(None)
            )
            if len(members) == 1:
                annotation = members[0]

        target = targets[target_name]
        optional = not field.is_required()
        if annotation is reference_type:
            fields[name] = models.ForeignKey(
                target,
                on_delete=models.PROTECT,
                null=optional,
                blank=optional,
                related_name='+',
            )
        elif get_origin(annotation) is list and get_args(annotation) == (
            reference_type,
        ):
            fields[name] = models.ManyToManyField(
                target, blank=optional, related_name='+', symmetrical=False
            )
    return fields


def _check_orm_relationships() -> None:
    organization_model = apps.get_model('fhir_r5', 'Organization')
    patient_model = apps.get_model('fhir_r5', 'Patient')
    appointment_model = apps.get_model('fhir_r5', 'Appointment')

    organization = organization_model.objects.create(fhir_id='org-1')
    patient = patient_model.objects.create(
        fhir_id='patient-1', managing_organization=organization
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


def _configure_fhir_apps() -> dict[str, str]:
    labels = {release: f'fhir_{release.lower()}' for release in FHIR_PACKAGES}
    for app_label in labels.values():
        package = Path(app_label)
        migrations_dir = package / 'migrations'
        migrations_dir.mkdir(parents=True)
        (package / '__init__.py').touch()
        (package / 'models.py').touch()
        (migrations_dir / '__init__.py').touch()
    settings.INSTALLED_APPS = list(labels.values())
    settings.MIGRATION_MODULES = {}
    return labels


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
    # Render the whole release before creating tables. SQLite permits forward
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
    labels = _configure_fhir_apps()
    django.setup()
    schemas = discover_fhir_models()
    if not all_models:
        representative = {
            'Appointment',
            'Observation',
            'Organization',
            'Patient',
        }
        schemas = [
            schema for schema in schemas if schema.__name__ in representative
        ]
    releases = _schemas_by_release(schemas)
    relationships: dict[tuple[str, str], list[tuple[str, str, bool]]] = {}
    for release, registry in releases.items():
        app_label = labels[release]
        reference_type = import_module(
            f'{FHIR_PACKAGES[release]}.fhirtypes'
        ).ReferenceType
        targets = {
            name: f'{app_label}.{name}'
            for name in registry
            if name not in {'Resource', 'DomainResource'}
        }
        for name, schema in registry.items():
            field_names = fhir_field_names(schema)
            fields = _reference_fields(schema, reference_type, targets)
            pydantic_to_django(
                schema,
                name,
                f'{app_label}.models',
                field_names=field_names,
                field_overrides=fields,
            )
            relationships[app_label, name] = [
                (
                    field_names.get(field_name, camel_to_snake(field_name)),
                    field.remote_field.model.lower(),
                    field.many_to_many,
                )
                for field_name, field in fields.items()
            ]

    model_count = sum(
        len(list(apps.get_app_config(label).get_models()))
        for label in labels.values()
    )
    assert model_count == len(schemas)

    call_command('check')
    if all_models:
        for label in labels.values():
            _write_initial_migration(label)
        invalidate_caches()
    else:
        call_command('makemigrations', *labels.values(), verbosity=0)
    call_command('migrate', verbosity=0)
    call_command(
        'makemigrations',
        *labels.values(),
        check=True,
        dry_run=True,
        verbosity=0,
    )

    executor = MigrationExecutor(connection)
    assert not executor.migration_plan(executor.loader.graph.leaf_nodes())
    migrated = executor.loader.project_state().apps
    tables = set(connection.introspection.table_names())
    for (app_label, name), expected_fields in relationships.items():
        model = migrated.get_model(app_label, name)
        assert model._meta.db_table in tables
        for field_name, target, many_to_many in expected_fields:
            field = model._meta.get_field(field_name)
            assert field.related_model._meta.label_lower == target
            assert field.many_to_many == many_to_many
            if many_to_many:
                assert field.remote_field.through._meta.db_table in tables

    observation = migrated.get_model('fhir_r5', 'Observation')
    assert isinstance(observation._meta.get_field('subject'), models.JSONField)
    assert isinstance(
        observation._meta.get_field('instantiates_canonical'), models.CharField
    )
    _check_orm_relationships()

    count = sum(len(fields) for fields in relationships.values())
    print(f'Migrated {model_count} FHIR models with {count} relationships.')
