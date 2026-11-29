"""Explicit persistence overrides for code generation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

UnknownTypeStrategy = Literal['error', 'json']


@dataclass(frozen=True, slots=True)
class FieldOverride:
    """Override a generated field name or its complete Django expression."""

    target_name: str | None = None
    django_field: str | None = None
