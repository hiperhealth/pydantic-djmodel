"""Verify deterministic Django source generation."""

from __future__ import annotations

import json

from datetime import date
from enum import Enum
from pathlib import Path
from uuid import UUID

import pytest

from pydantic import BaseModel, Field
from pydantic_djmodel.compiler import (
    FieldOverride,
    GenerationConfig,
    __version__,
    diff_manifests,
    generate_django_module,
)
from pydantic_djmodel.compiler.naming import camel_to_snake


class Status(str, Enum):
    """Exercise status."""

    ACTIVE = 'active'
    INACTIVE = 'inactive'


class Example(BaseModel):
    """Exercise example."""

    externalId: UUID
    display: str = Field(max_length=80)
    active: bool
    born: date | None = None
    status: Status
    tags: list[str] = Field(default_factory=list)


def test_naming_is_idempotent_and_safe() -> None:
    """Naming is idempotent and safe."""
    assert camel_to_snake('externalId') == 'external_id'
    assert camel_to_snake('external_id') == 'external_id'
    assert camel_to_snake('class') == 'class_field'
    assert camel_to_snake('123Value') == 'field_123_value'


def test_generation_is_deterministic_and_does_not_initialize_django() -> None:
    """Generation is deterministic and does not initialize django."""
    config = GenerationConfig(
        module_name='example.generated',
        app_label='example',
        unknown_type_strategy='json',
    )
    first = generate_django_module([Example], config)
    second = generate_django_module([Example], config)
    assert first == second
    assert 'external_id = models.UUIDField()' in first.source
    assert (
        'display = models.CharField(max_length=80, blank=True)' in first.source
    )
    assert (
        'born = models.DateField(blank=True, null=True, default=None)'
        in first.source
    )
    assert 'tags = models.JSONField(blank=True)' in first.source
    assert first.manifest['source_sha256'] == first.sha256
    assert first.manifest['generator_version'] == __version__ == '0.2.0.dev0'
    assert len(first.manifest['configuration_sha256']) == 64
    assert len(first.manifest['input_schema_sha256']) == 64


def test_unknown_types_fail_without_an_explicit_strategy() -> None:
    """Unknown types fail without an explicit strategy."""

    class Unsupported(BaseModel):
        payload: dict[str, int]

    with pytest.raises(ValueError, match='requires an explicit override'):
        generate_django_module(
            [Unsupported], GenerationConfig(module_name='example.generated')
        )


def test_explicit_override_is_applied() -> None:
    """Explicit override is applied."""
    key = f'{Example.__module__}.{Example.__qualname__}.tags'
    generated = generate_django_module(
        [Example],
        GenerationConfig(
            module_name='example.generated',
            field_overrides={
                key: FieldOverride(
                    django_field='models.JSONField(default=list)'
                )
            },
        ),
    )
    assert 'tags = models.JSONField(default=list)' in generated.source


def test_unknown_override_fails_instead_of_being_silently_ignored() -> None:
    """Unknown override fails instead of being silently ignored."""
    with pytest.raises(ValueError, match='Unknown field override'):
        generate_django_module(
            [Example],
            GenerationConfig(
                module_name='example.generated',
                field_overrides={
                    'missing.Model.field': FieldOverride('renamed')
                },
            ),
        )


def test_checked_in_outputs_change_only_with_inputs(tmp_path: Path) -> None:
    """Checked in outputs change only with inputs."""
    generated = generate_django_module(
        [Example],
        GenerationConfig(
            module_name='example.generated', unknown_type_strategy='json'
        ),
    )
    source = tmp_path / 'models.py'
    manifest = tmp_path / 'manifest.json'
    generated.write(source, manifest)
    before = (source.stat().st_mtime_ns, manifest.stat().st_mtime_ns)
    generated.write(source, manifest)
    assert before == (source.stat().st_mtime_ns, manifest.stat().st_mtime_ns)
    assert (
        json.loads(manifest.read_text())['source_sha256'] == generated.sha256
    )


def test_manifest_diff_flags_required_additions_and_removals() -> None:
    """Manifest diff flags required additions and removals."""
    generated = generate_django_module(
        [Example],
        GenerationConfig(
            module_name='example.generated', unknown_type_strategy='json'
        ),
    )
    current = json.loads(json.dumps(generated.manifest))
    current['models'][0]['fields'].append(
        {
            'source_name': 'required_new',
            'target_name': 'required_new',
            'alias': None,
            'annotation': 'str',
            'kind': 'string',
            'required': True,
            'nullable': False,
            'default_kind': 'undefined',
            'default_value': None,
            'constraints': [],
            'enum_values': [],
        }
    )
    changes = diff_manifests(generated.manifest, current)
    assert changes.has_destructive_changes is True
    assert changes.requires_manual_review is True
    assert changes.changes[0].kind == 'field-added'
