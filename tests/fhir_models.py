"""Discover FHIR schemas and adapt their names for Django tests."""

from importlib import import_module
from pkgutil import walk_packages

import fhir.resources

from pydantic import BaseModel
from pydantic_djmodel.core import camel_to_snake


def schema_id(schema: type[BaseModel]) -> str:
    """Return a stable ID for a collected FHIR model."""
    return f'{schema.__module__}.{schema.__name__}'.removeprefix(
        'fhir.resources.'
    )


def discover_fhir_models() -> list[type[BaseModel]]:
    """Find the Pydantic model classes defined by the package."""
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
    return sorted(schemas, key=schema_id)


def fhir_field_names(schema: type[BaseModel]) -> dict[str, str]:
    """Adapt FHIR fields that conflict with Django naming rules."""
    names = {}
    for name in schema.model_fields:
        if name in {'id', 'check'}:
            # Keep Django's primary key and model system-check method.
            names[name] = f'fhir_{name}'
        elif '__' in name:
            names[name] = camel_to_snake(name).replace('__', '_')
    return names
