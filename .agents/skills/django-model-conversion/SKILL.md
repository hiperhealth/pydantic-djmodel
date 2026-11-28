---
name: django-model-conversion
description: Change pydantic-djmodel model generation while preserving Django app loading and migration behavior. Use for converter APIs, field types, names, defaults, nullability, or JSON storage.
---

# Work on model conversion

1. Read `src/pydantic_djmodel/core.py`, `tests/models.py`, and the relevant
   tests and usage guide. Trace how the downstream app calls the factory from
   its models module.
2. Keep application startup with the consumer. Verify the converter can be
   imported with no Django settings and that Django discovers the generated
   class during its normal app loading.
3. Trace how the annotation, optional or union members, and Pydantic defaults
   become Django field options. Check normalized names for collisions and
   preserve Django's primary key behavior. For JSON fields, check the
   JSON-compatible value that the ORM will actually receive.
4. Verify that any new default is safe across instances and can be serialized
   by Django migrations. Treat nullability, renames, and storage type changes as
   potential changes to existing data.
5. Confirm the affected cases with focused tests. For schema changes, run Django
   checks, generate and apply a migration, and save and reload a row using
   [testing-standards](../testing-standards/SKILL.md).

Keep supported mappings and migration advice in `docs/installation.md`.
