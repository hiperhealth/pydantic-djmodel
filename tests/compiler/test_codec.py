"""Exercise lossless static compiler value codecs."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from pydantic import BaseModel
from pydantic_djmodel.compiler.codec import decode, encode


@pytest.mark.parametrize(
    'value',
    [
        None,
        True,
        12,
        1.5,
        '',
        b'\x00\xff',
        date(2000, 1, 1),
        datetime(2000, 1, 1, tzinfo=timezone(timedelta(hours=3))),
        time(12, 30),
        timedelta(days=-2, seconds=3),
        Decimal('1.2300'),
        UUID(int=1),
        [1, 'x'],
        (1, 'x'),
        {'a', 'b'},
        frozenset([1, 2]),
        {1: ('x', Decimal('0.01')), 2: []},
    ],
)
def test_tagged_values_round_trip_without_loss(value: Any) -> None:
    """Tagged values round trip without loss."""
    assert encode(decode(encode(value), {})) == encode(value)
    assert type(decode(encode(value), {})) is type(value)


def test_mapping_omission_and_union_branch_are_preserved() -> None:
    """Mapping omission and union branch are preserved."""

    class A(BaseModel):
        value: int = 1

    class B(BaseModel):
        value: int = 1

    class Container(BaseModel):
        nested: A | B
        omitted: int | None = None

    models: list[type[BaseModel]] = [A, B, Container]
    registry = {f'{m.__module__}.{m.__qualname__}': m for m in models}
    value = Container(nested=B())
    restored = decode(encode(value), registry)
    assert type(restored.nested) is B
    assert restored.model_fields_set == {'nested'}
    assert restored.nested.model_fields_set == set()


@pytest.mark.parametrize(
    'value', [float('nan'), float('inf'), object(), complex(1, 2)]
)
def test_opaque_values_never_silently_stringify(value: Any) -> None:
    """Opaque values never silently stringify."""
    with pytest.raises(ValueError):
        encode(value)


def test_unregistered_types_and_unknown_tags_are_not_imported() -> None:
    """Unregistered types and unknown tags are not imported."""
    with pytest.raises(ValueError, match='Unknown model'):
        decode(
            {
                't': 'model',
                'model': 'untrusted.module.Type',
                'set': [],
                'v': {},
            },
            {},
        )
    with pytest.raises(ValueError, match='Unknown preserved-value tag'):
        decode({'t': 'callable', 'v': 'untrusted.module.function'}, {})


def test_enum_union_branch_is_not_coerced_to_its_scalar_value() -> None:
    """Enum union branch is not coerced to its scalar value."""
    from enum import IntEnum

    class Choice(IntEnum):
        FIRST = 1

    class Container(BaseModel):
        value: Choice | int

    registry = {f'{Container.__module__}.{Container.__qualname__}': Container}
    for value in (Container(value=Choice.FIRST), Container(value=1)):
        restored = decode(encode(value), registry)
        assert type(restored.value) is type(value.value)
    with pytest.raises(ValueError, match='Unknown enum'):
        decode({'t': 'enum', 'enum': 'untrusted.Enum', 'v': 1}, registry)
