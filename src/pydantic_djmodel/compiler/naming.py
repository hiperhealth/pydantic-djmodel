"""Stable identifiers for generated Django source."""

from __future__ import annotations

import keyword
import re


def camel_to_snake(value: str) -> str:
    """Convert camel/Pascal case to an idempotent snake-case identifier."""
    first_pass = re.sub(r'(.)([A-Z][a-z]+)', r'\1_\2', value)
    snake = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', first_pass)
    snake = re.sub(r'[^a-zA-Z0-9_]+', '_', snake).strip('_').lower()
    snake = re.sub(r'_+', '_', snake)
    if not snake:
        raise ValueError('A generated field name cannot be empty')
    if snake[0].isdigit():
        snake = f'field_{snake}'
    if keyword.iskeyword(snake):
        snake = f'{snake}_field'
    return snake


def stable_identifier(value: str, *, limit: int = 63) -> str:
    """Make a bounded SQL identifier with a stable hash suffix."""
    import hashlib

    normalized = camel_to_snake(value)
    if len(normalized) <= limit:
        return normalized
    return (
        normalized[: limit - 13]
        + '_'
        + hashlib.sha256(normalized.encode()).hexdigest()[:12]
    )


def validate_identifier(value: str, *, path: str, model: bool = False) -> None:
    """Reject identifiers reserved by Python or Django."""
    reserved = {
        'id',
        'pk',
        'objects',
        'save',
        'delete',
        'clean',
        'full_clean',
        'Meta',
        'check',
        'clean_fields',
        'validate_unique',
        'validate_constraints',
        'refresh_from_db',
        'arefresh_from_db',
        'asave',
        'adelete',
        'serializable_value',
        'get_deferred_fields',
        'prepare_database_save',
        'unique_error_message',
        'date_error_message',
    }
    if (
        not value.isidentifier()
        or keyword.iskeyword(value)
        or value.startswith('_')
        or '__' in value
    ):
        raise ValueError(f'{path}: invalid generated identifier {value!r}')
    if not model and (value in reserved or value.endswith('_')):
        raise ValueError(
            f'{path}: reserved Django field name {value!r}; choose a '
            'target-name override'
        )
