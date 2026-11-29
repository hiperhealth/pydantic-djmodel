"""Explicit consumer-owned mapping policy registration (no domain imports)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .ir import FieldIR, ModelIR


@dataclass(frozen=True, slots=True)
class FieldMapping:
    """Select storage and retention policy for one field."""

    strategy: str
    preservation: str = 'validated-value'


@dataclass(frozen=True, slots=True)
class MappingProfile:
    """Group the mapping rules for a compiler consumer."""

    name: str
    version: str
    select: Callable[[ModelIR, FieldIR], FieldMapping]


_SCALARS = {
    'string',
    'integer',
    'boolean',
    'float',
    'bytes',
    'date',
    'datetime',
    'time',
    'duration',
    'uuid',
    'uri',
    'decimal',
    'enum',
    'literal',
}


def _default(model: ModelIR, field: FieldIR) -> FieldMapping:
    if field.kind in _SCALARS:
        return FieldMapping('scalar')
    if field.kind == 'model':
        return FieldMapping('owned')
    if (
        field.kind == 'list'
        and field.type_ir is not None
        and field.type_ir.children[0].kind in _SCALARS | {'model'}
    ):
        return FieldMapping('ordered')
    raise ValueError(
        f'{model.identity}.{field.source_name}: {field.kind} requires an '
        'explicit override '
        'or preservation profile'
    )


def _preserve(model: ModelIR, field: FieldIR) -> FieldMapping:
    if field.kind == 'unknown':
        raise ValueError(
            f'{model.identity}.{field.source_name}: opaque values require a '
            'consumer adapter'
        )
    if field.kind in {'enum', 'literal'} and (
        len({type(v) for v in field.enum_values}) != 1
        or type(field.enum_values[0]) not in {str, int, bool}
    ):
        return FieldMapping('json', 'tagged-value-v1')
    try:
        return _default(model, field)
    except ValueError:
        return FieldMapping('json', 'tagged-value-v1')


_PROFILES: dict[str, MappingProfile] = {
    'default': MappingProfile('default', '1.0.0', _default),
    'preserve': MappingProfile('preserve', '1.0.0', _preserve),
}


def register_profile(profile: MappingProfile) -> None:
    """Register a build-time policy under a unique name."""
    if not profile.name or not profile.version or not callable(profile.select):
        raise ValueError(
            'Mapping profile requires a name, exact version and selector'
        )
    if profile.name in _PROFILES:
        raise ValueError(f'Mapping profile already registered: {profile.name}')
    _PROFILES[profile.name] = profile


def get_profile(name: str) -> MappingProfile:
    """Look up a registered field mapping profile."""
    try:
        return _PROFILES[name]
    except KeyError as exc:
        raise ValueError(f'Unknown mapping profile: {name}') from exc
