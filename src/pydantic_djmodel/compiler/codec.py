"""Preserve explicitly selected values as non-executable tagged JSON."""

from __future__ import annotations

import base64
import math

from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, get_args
from uuid import UUID

from pydantic import AnyUrl, BaseModel


def encode(value: Any, *, _active: frozenset[int] = frozenset()) -> Any:
    """Encode a supported value with a lossless type tag."""
    if isinstance(value, Enum):
        return {
            't': 'enum',
            'enum': f'{type(value).__module__}.{type(value).__qualname__}',
            'v': encode(value.value),
        }
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError('Non-finite values require an explicit codec')
        return value
    if id(value) in _active:
        raise ValueError(
            'Cyclic value instances cannot be persisted (recursive schemas '
            'are supported)'
        )
    active = _active | {id(value)}

    def child(item: Any) -> Any:
        return encode(item, _active=active)

    if isinstance(value, BaseModel):
        return {
            't': 'model',
            'model': f'{type(value).__module__}.{type(value).__qualname__}',
            'set': sorted(value.model_fields_set),
            'v': {
                name: child(getattr(value, name))
                for name in type(value).model_fields
            },
        }
    if isinstance(value, bytes):
        return {'t': 'bytes', 'v': base64.b64encode(value).decode('ascii')}
    if isinstance(value, Decimal | UUID | AnyUrl):
        tag = (
            'decimal'
            if isinstance(value, Decimal)
            else 'uuid'
            if isinstance(value, UUID)
            else 'uri'
        )
        return {'t': tag, 'v': str(value)}
    if isinstance(value, datetime | date | time):
        return {'t': type(value).__name__, 'v': value.isoformat()}
    if isinstance(value, timedelta):
        return {
            't': 'duration',
            'v': [value.days, value.seconds, value.microseconds],
        }
    if isinstance(value, dict):
        return {
            't': 'dictionary',
            'v': [[child(k), child(v)] for k, v in value.items()],
        }
    if isinstance(value, list | tuple | set | frozenset):
        items = [child(v) for v in value]
        if isinstance(value, set | frozenset):
            import json

            items.sort(key=lambda item: json.dumps(item, sort_keys=True))
        return {'t': type(value).__name__, 'v': items}
    raise ValueError(
        'Unsupported value type: '
        f'{type(value).__module__}.{type(value).__qualname__}'
    )


def decode(value: Any, registry: Mapping[str, type[BaseModel]]) -> Any:
    """Rebuild a tagged value using the provided schema classes."""
    if not isinstance(value, dict):
        if value is None or type(value) in (str, bool, int, float):
            return value
        raise ValueError('Invalid tagged value')
    tag = value.get('t')
    raw: Any = value.get('v')
    if tag == 'enum':
        # Resolve only enums reachable from caller-supplied model annotations.
        # Persisted identifiers never cause dynamic imports.
        enums: dict[str, type[Enum]] = {}
        seen: set[type[BaseModel]] = set()

        def visit(annotation: object) -> None:
            if isinstance(annotation, type):
                if issubclass(annotation, Enum):
                    enums[
                        f'{annotation.__module__}.{annotation.__qualname__}'
                    ] = annotation
                elif (
                    issubclass(annotation, BaseModel)
                    and annotation not in seen
                ):
                    seen.add(annotation)
                    for info in annotation.model_fields.values():
                        visit(info.annotation)
            for argument in get_args(annotation):
                visit(argument)

        for model_type in registry.values():
            visit(model_type)
        enum_name = value.get('enum')
        enum_type = (
            enums.get(enum_name) if isinstance(enum_name, str) else None
        )
        if enum_type is None:
            raise ValueError('Unknown enum identity in preserved value')
        return enum_type(decode(raw, registry))
    if tag == 'model':
        model_name = value.get('model')
        model = (
            registry.get(model_name) if isinstance(model_name, str) else None
        )
        if model is None:
            raise ValueError('Unknown model identity in preserved value')
        instance = getattr(model, 'model_validate')(
            {k: decode(v, registry) for k, v in raw.items()},
            by_alias=False,
            by_name=True,
        )
        fields_set = set(value['set'])
        if not fields_set.issubset(model.model_fields):
            raise ValueError('Invalid preserved field presence')
        instance.__pydantic_fields_set__ = fields_set
        if encode(instance) != value:
            raise ValueError(
                'Reconstruction changed the preserved value; supply an '
                'idempotent model adapter'
            )
        return instance
    scalars: dict[str, Callable[[str], object]] = {
        'decimal': Decimal,
        'uuid': UUID,
        'uri': AnyUrl,
        'date': date.fromisoformat,
        'datetime': datetime.fromisoformat,
        'time': time.fromisoformat,
    }
    if tag in scalars:
        return scalars[tag](raw)
    if tag == 'bytes':
        return base64.b64decode(raw, validate=True)
    if tag == 'duration':
        return timedelta(days=raw[0], seconds=raw[1], microseconds=raw[2])
    if tag == 'dictionary':
        return {decode(k, registry): decode(v, registry) for k, v in raw}
    if tag in ('list', 'tuple', 'set', 'frozenset'):
        constructor = {
            'list': list,
            'tuple': tuple,
            'set': set,
            'frozenset': frozenset,
        }[tag]
        return constructor(decode(v, registry) for v in raw)
    raise ValueError(f'Unknown preserved-value tag: {tag}')
