"""Migration-serializable scalar validators for checked-in generated fields."""

from __future__ import annotations

import re

from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible

from .compiler.codec import decode


@deconstructible
class ScalarConstraints:
    """Validate scalar constraints recorded in migrations."""

    def __init__(self, constraints: dict[str, Any]) -> None:
        self.constraints = constraints

    def __call__(self, value: Any) -> None:
        """Validate the supplied scalar value."""
        for name, bound in self.constraints.items():
            if isinstance(bound, dict):
                bound = decode(bound, {})
            if isinstance(value, Decimal) and name in {
                'gt',
                'ge',
                'lt',
                'le',
                'multiple_of',
            }:
                bound = Decimal(str(bound))
            valid = True
            if name == 'gt':
                valid = value > bound
            elif name == 'ge':
                valid = value >= bound
            elif name == 'lt':
                valid = value < bound
            elif name == 'le':
                valid = value <= bound
            elif name == 'multiple_of':
                valid = Decimal(str(value)) % Decimal(str(bound)) == 0
            elif name == 'min_length':
                valid = len(value) >= bound
            elif name == 'max_length':
                valid = len(value) <= bound
            elif name == 'pattern':
                valid = re.search(bound, value) is not None
            if not valid:
                raise ValidationError(
                    'Value violates generated scalar constraint.',
                    code='generated_constraint',
                )

    def __eq__(self, other: object) -> bool:
        """Compare validators by their constraint configuration."""
        return (
            isinstance(other, ScalarConstraints)
            and self.constraints == other.constraints
        )
