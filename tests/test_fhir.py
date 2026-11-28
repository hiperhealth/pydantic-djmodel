"""Test the Django models produced from installed FHIR schemas."""

from importlib import import_module
from pkgutil import walk_packages

import fhir.resources
import pytest

from django.db import migrations, models
from django.db.migrations.state import ModelState
from django.db.migrations.writer import MigrationWriter
from django.test.utils import isolate_apps
from fhir.resources.medication import Medication
from pydantic import BaseModel
from pydantic_djmodel.core import camel_to_snake, pydantic_to_django


def _schema_id(schema: type[BaseModel]) -> str:
    return f'{schema.__module__}.{schema.__name__}'.removeprefix(
        'fhir.resources.'
    )


def _discover_fhir_models() -> list[type[BaseModel]]:
    schemas: set[type[BaseModel]] = set()
    package = fhir.resources
    modules = [package.__name__]
    modules.extend(
        entry.name
        for entry in walk_packages(package.__path__, f'{package.__name__}.')
    )
    for module_name in modules:
        module = import_module(module_name)
        # Count each schema at its definition, including nested resource types.
        schemas.update(
            value
            for value in vars(module).values()
            if isinstance(value, type)
            and issubclass(value, BaseModel)
            and value.__module__ == module.__name__
        )
    assert schemas, 'No FHIR models were discovered'
    return sorted(schemas, key=_schema_id)


def _fhir_field_names(schema: type[BaseModel]) -> dict[str, str]:
    names = {}
    for name in schema.model_fields:
        if name in {'id', 'check'}:
            # Keep Django's primary key and model system-check method.
            names[name] = f'fhir_{name}'
        elif '__' in name:
            names[name] = camel_to_snake(name).replace('__', '_')
    return names


@pytest.mark.parametrize('schema', _discover_fhir_models(), ids=_schema_id)
def test_fhir_model_schema(schema: type[BaseModel]) -> None:
    """Preserve every FHIR field and generate a valid Django migration."""
    overrides = _fhir_field_names(schema)
    # The same model name appears in multiple FHIR releases.
    with isolate_apps():
        model = pydantic_to_django(
            schema, schema.__name__, app_label='tests', field_names=overrides
        )
        assert not model.check()
        assert isinstance(model._meta.pk, models.AutoField)

        state = ModelState.from_model(model)
        expected = {
            overrides.get(name, camel_to_snake(name))
            for name in schema.model_fields
        }
        assert len(state.fields) == len(schema.model_fields) + 1
        assert set(state.fields) == expected | {'id'}

        migration = migrations.Migration('0001_initial', 'tests')
        migration.operations = [
            migrations.CreateModel(state.name, list(state.fields.items()))
        ]
        source = MigrationWriter(migration).as_string()
        compile(source, filename='<fhir-migration>', mode='exec')


def test_fhir_medication() -> None:
    """Validate synthetic data and preserve scalar and nested FHIR values."""
    medication_model = pydantic_to_django(
        Medication,
        'FHIRMedication',
        __name__,
        field_names=_fhir_field_names(Medication),
    )

    fields = medication_model._meta
    assert isinstance(fields.get_field('fhir_id'), models.CharField)
    assert fields.get_field('fhir_id').null
    assert isinstance(fields.get_field('status'), models.CharField)
    assert isinstance(fields.get_field('code'), models.JSONField)

    resource = Medication.model_validate(
        {
            'id': 'sample-1',
            'status': 'active',
            'code': {'text': 'Example product'},
        }
    ).model_dump(mode='json')
    record = medication_model(
        fhir_id=resource['id'],
        status=resource['status'],
        code=resource['code'],
    )
    record.full_clean()
    assert record.pk is None
    assert record.fhir_id == 'sample-1'
    assert record.status == 'active'
    assert record.code == {'text': 'Example product'}
