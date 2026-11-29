"""Exercise persistence in a test-created database."""

import json

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import django

from django.conf import settings

settings.configure(
    INSTALLED_APPS=['generated_app'],
    DATABASES={
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': str(Path.cwd() / 'synthetic.sqlite3'),
        }
    },
    DEFAULT_AUTO_FIELD='django.db.models.BigAutoField',
    USE_TZ=True,
    TIME_ZONE='UTC',
    SECRET_KEY='synthetic-test-only',
)
django.setup()

from django.core.management import call_command  # noqa: E402
from django.db import IntegrityError, transaction  # noqa: E402
from generated_app import models  # noqa: E402
from pydantic_djmodel.compiler import Mapper  # noqa: E402
from pydantic_djmodel.compiler.codec import encode  # noqa: E402
from sample_schema import (  # noqa: E402
    Component,
    Node,
    NumberChoice,
    Sample,
    TextChoice,
)

call_command('check', verbosity=0)
call_command('makemigrations', 'generated_app', verbosity=0)
call_command('migrate', verbosity=0)
call_command(
    'makemigrations', 'generated_app', check=True, dry_run=True, verbosity=0
)
mapper = Mapper(models, [Component, Node, NumberChoice, Sample, TextChoice])


def sample(index: int = 0) -> Sample:
    """Exercise sample."""
    return Sample.model_validate(
        {
            'external-id': str(UUID(int=index + 1)),
            'label': {'text': ''},
            'born': date(2020, 1, 1),
            'at': datetime(
                2020,
                1,
                1,
                2,
                3,
                4,
                123456,
                tzinfo=timezone(timedelta(hours=-4)),
            ),
            'clock': time(10, 20, 30, 123456),
            'duration': timedelta(days=-1, microseconds=12),
            'blob': b'\x00\xffsynthetic',
            'link': 'https://example.invalid/synthetic',
            'level': 1,
            'color': 'red',
            'enabled': True,
            'component': Component(label='Alpha', price='12.30'),
            'items': [
                Component(label='Beta', price='0.01'),
                Component(label='Gamma', price='99.99'),
            ],
            'counts': [index, 0, index],
            'links': [
                'https://example.invalid/a',
                'https://example.invalid/b',
            ],
            'optionalComponents': [
                None,
                Component(label='Delta', price='1.00'),
            ],
            'amounts': [Decimal('1.20'), Decimal('0.00')],
            'nullableItems': None,
            'explicitNull': None,
            'tree': Node(
                label='root',
                next=Node(label='next'),
                children=[Node(label='left'), Node(label='right')],
            ),
            'choice': TextChoice(kind='text', value='hello')
            if index % 2
            else NumberChoice(kind='number', value=index),
            'scalarChoice': '01' if index % 2 else index,
            'dimensions': (index, 'x'),
            'labels': {'a', 'b'},
            'flags': frozenset([1, 2]),
            'prices': {'first': Decimal('1.2300'), 'second': Decimal('0.02')},
            'external': 'example:v1:opaque-key',
        }
    )


for index in range(25):
    value = sample(index)
    if index % 3 == 0:
        value.nullableItems = []
    elif index % 3 == 1:
        value.nullableItems = ['', 'synthetic']
    row = mapper.persist(value)
    restored = mapper.reconstruct(row, Sample)
    assert encode(restored) == encode(value)
    assert restored.model_dump(
        mode='json', by_alias=True, exclude_unset=True
    ) == value.model_dump(mode='json', by_alias=True, exclude_unset=True)
    assert (
        'omitted' not in restored.model_fields_set
        and 'explicitNull' in restored.model_fields_set
    )
    assert restored.at.utcoffset() == timedelta(hours=-4)
    assert row.at.astimezone(UTC) == value.at.astimezone(UTC)
    assert [child.ordinal for child in row.djmodel_counts.all()] == [0, 1, 2]
    assert restored.items[0].label == 'Beta'

# A required but omitted source-factory is never executed by a migration.
# Generated state rejects post-validation edits or stale/tampered projections.
value = sample()
row = mapper.persist(value)
models.Sample.objects.filter(pk=row.pk).update(title='tampered')
try:
    mapper.reconstruct(row, Sample)
except ValueError as exc:
    assert 'mismatch' in str(exc)
else:
    raise AssertionError('Tampered projection was accepted')

row = mapper.persist(sample())
row.djmodel_counts.filter(ordinal=1).delete()
try:
    mapper.reconstruct(row, Sample)
except ValueError as exc:
    assert 'order' in str(exc)
else:
    raise AssertionError('Non-contiguous collection was accepted')

row = mapper.persist(sample())
try:
    with transaction.atomic():
        models.SampleCountsItem.objects.create(parent=row, ordinal=0, value=1)
except IntegrityError:
    pass
else:
    raise AssertionError('Duplicate ordinal was accepted')

try:
    with transaction.atomic():
        models.Component.objects.filter(pk=row.component_id).update(
            price=Decimal('-1')
        )
except IntegrityError:
    pass
else:
    raise AssertionError('Generated database scalar constraint was bypassed')

# Source validation errors and late database failures cannot leave partial
# graphs.
before = {
    m.__name__: m.objects.count()
    for m in (models.Sample, models.Component, models.Node)
}
invalid = sample().model_copy(update={'counts': [1001]})
try:
    mapper.persist(invalid)
except ValueError:
    pass
else:
    raise AssertionError('Source model constraint was bypassed')
assert before == {
    m.__name__: m.objects.count()
    for m in (models.Sample, models.Component, models.Node)
}
from unittest.mock import patch  # noqa: E402

with patch.object(
    models.SampleCountsItem,
    'save',
    side_effect=ValueError('synthetic late failure'),
):
    try:
        mapper.persist(sample())
    except ValueError:
        pass
    else:
        raise AssertionError('Expected synthetic persistence failure')
assert before == {
    m.__name__: m.objects.count()
    for m in (models.Sample, models.Component, models.Node)
}

# Finite recursive values work, cyclic value instances do not.
cyclic = Node(label='cycle')
cyclic.next = cyclic
try:
    mapper.persist(cyclic)
except ValueError as exc:
    assert 'Cyclic' in str(exc)
else:
    raise AssertionError('Cyclic value was accepted')
print(
    json.dumps(
        {
            'round_trips': 25,
            'migrations': 'applied-to-disposable-sqlite',
            'negative_checks': 7,
        }
    )
)

# Same names with a changed type must not reuse a stale binding.
Sample.model_fields['title'].annotation = int
Sample.model_rebuild(force=True)
try:
    Mapper(models, [Component, Node, NumberChoice, Sample, TextChoice])
except ValueError as exc:
    assert 'Stale' in str(exc)
else:
    raise AssertionError('Stale schema binding was accepted')
