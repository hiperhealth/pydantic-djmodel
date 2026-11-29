"""Deterministic, review-oriented generated-schema manifest diffs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Literal

ChangeSeverity = Literal[
    'additive',
    'ambiguous',
    'data-migration-required',
    'destructive',
]


@dataclass(frozen=True, slots=True)
class SchemaChange:
    """Describe a change requiring a migration decision."""

    path: str
    kind: str
    severity: ChangeSeverity
    before: object = None
    after: object = None

    def as_dict(self) -> dict[str, object]:
        """Return the change or schema as serializable data."""
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ManifestDiff:
    """Stable comparison result for two generator manifests."""

    changes: tuple[SchemaChange, ...]

    @property
    def has_destructive_changes(self) -> bool:
        """Exercise has destructive changes."""
        return any(change.severity == 'destructive' for change in self.changes)

    @property
    def requires_manual_review(self) -> bool:
        """Exercise requires manual review."""
        return any(change.severity != 'additive' for change in self.changes)

    def as_dict(self) -> dict[str, object]:
        """Return the change or schema as serializable data."""
        return {
            'has_destructive_changes': self.has_destructive_changes,
            'requires_manual_review': self.requires_manual_review,
            'changes': [change.as_dict() for change in self.changes],
        }


def _models(manifest: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    result: dict[str, Mapping[str, object]] = {}
    raw_models = manifest.get('models', [])
    if not isinstance(raw_models, list):
        raise ValueError('Manifest models must be a list')
    for model in raw_models:
        if not isinstance(model, Mapping):
            raise ValueError('Manifest model entries must be objects')
        module = model.get('source_module')
        name = model.get('source_name')
        if not isinstance(module, str) or not isinstance(name, str):
            raise ValueError(
                'Manifest models require source_module and source_name'
            )
        identity = f'{module}.{name}'
        if identity in result:
            raise ValueError(f'Duplicate manifest model: {identity}')
        result[identity] = model
    return result


def _fields(model: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    result: dict[str, Mapping[str, object]] = {}
    raw_fields = model.get('fields', [])
    if not isinstance(raw_fields, list):
        raise ValueError('Manifest fields must be a list')
    for field in raw_fields:
        if not isinstance(field, Mapping) or not isinstance(
            field.get('source_name'), str
        ):
            raise ValueError('Manifest fields require source_name')
        name = str(field['source_name'])
        if name in result:
            raise ValueError(f'Duplicate manifest field: {name}')
        result[name] = field
    return result


def _field_change_severity(
    key: str, before: object, after: object
) -> ChangeSeverity:
    if key == 'target_name':
        # Renames require explicit review.
        return 'ambiguous'
    if key in {'mapping', 'type_ir', 'discriminator'}:
        return 'data-migration-required'
    if key in {'annotation', 'kind'}:
        return 'destructive'
    if key == 'required' and before is False and after is True:
        return 'destructive'
    if key == 'nullable' and before is True and after is False:
        return 'data-migration-required'
    if key in {'constraints', 'default_kind', 'default_value'}:
        return 'data-migration-required'
    if key == 'enum_values':
        previous = set(before) if isinstance(before, list | tuple) else set()
        current = set(after) if isinstance(after, list | tuple) else set()
        return 'destructive' if not previous.issubset(current) else 'additive'
    return 'ambiguous'


def diff_manifests(
    previous: Mapping[str, object], current: Mapping[str, object]
) -> ManifestDiff:
    """Compare manifests without guessing or applying a Django migration."""
    changes: list[SchemaChange] = []
    if previous.get('configuration') != current.get('configuration'):
        changes.append(
            SchemaChange(
                '$configuration',
                'generator-configuration-changed',
                'ambiguous',
                previous.get('configuration'),
                current.get('configuration'),
            )
        )
    if previous.get('generator_version') != current.get('generator_version'):
        changes.append(
            SchemaChange(
                '$generator_version',
                'generator-version-changed',
                'ambiguous',
                previous.get('generator_version'),
                current.get('generator_version'),
            )
        )
    for key in (
        'schema_version',
        'versions',
        'generator_commit',
        'mapping_profile',
        'source_metadata',
    ):
        if previous.get(key) != current.get(key):
            changes.append(
                SchemaChange(
                    f'${key}',
                    'provenance-or-policy-changed',
                    'ambiguous',
                    previous.get(key),
                    current.get(key),
                )
            )
    previous_models = _models(previous)
    current_models = _models(current)

    for identity in sorted(previous_models.keys() - current_models.keys()):
        changes.append(SchemaChange(identity, 'model-removed', 'destructive'))
    for identity in sorted(current_models.keys() - previous_models.keys()):
        changes.append(SchemaChange(identity, 'model-added', 'additive'))

    for identity in sorted(previous_models.keys() & current_models.keys()):
        before_model = previous_models[identity]
        after_model = current_models[identity]
        if before_model.get('target_name') != after_model.get('target_name'):
            changes.append(
                SchemaChange(
                    identity,
                    'model-target-name-changed',
                    'destructive',
                    before_model.get('target_name'),
                    after_model.get('target_name'),
                )
            )
        for key in ('db_table', 'validators', 'metadata'):
            if before_model.get(key) != after_model.get(key):
                changes.append(
                    SchemaChange(
                        f'{identity}.{key}',
                        'model-property-changed',
                        'ambiguous'
                        if key == 'db_table'
                        else 'data-migration-required',
                        before_model.get(key),
                        after_model.get(key),
                    )
                )
        before_fields = _fields(before_model)
        after_fields = _fields(after_model)
        for name in sorted(before_fields.keys() - after_fields.keys()):
            changes.append(
                SchemaChange(
                    f'{identity}.{name}', 'field-removed', 'destructive'
                )
            )
        for name in sorted(after_fields.keys() - before_fields.keys()):
            field = after_fields[name]
            safe = (
                field.get('required') is False or field.get('nullable') is True
            )
            severity: ChangeSeverity = 'additive' if safe else 'destructive'
            changes.append(
                SchemaChange(f'{identity}.{name}', 'field-added', severity)
            )
        for name in sorted(before_fields.keys() & after_fields.keys()):
            before_field = before_fields[name]
            after_field = after_fields[name]
            for key in sorted(before_field.keys() | after_field.keys()):
                before_value = before_field.get(key)
                after_value = after_field.get(key)
                if before_value == after_value:
                    continue
                changes.append(
                    SchemaChange(
                        f'{identity}.{name}.{key}',
                        'field-property-changed',
                        _field_change_severity(key, before_value, after_value),
                        before_value,
                        after_value,
                    )
                )

    if not changes and previous.get('source_sha256') != current.get(
        'source_sha256'
    ):
        changes.append(
            SchemaChange(
                '$source_sha256',
                'rendered-source-changed',
                'ambiguous',
                previous.get('source_sha256'),
                current.get('source_sha256'),
            )
        )
    return ManifestDiff(tuple(changes))


def migration_proposal(diff: ManifestDiff) -> dict[str, object]:
    """Produce a schema change summary for manual migration review."""
    return {
        'schema_version': '1.0.0',
        'applies_migrations': False,
        'requires_human_approval': bool(diff.changes),
        **diff.as_dict(),
        'proposals': [
            {
                'path': change.path,
                'action': 'review-rename'
                if change.path.endswith('target_name')
                or change.kind == 'model-target-name-changed'
                else 'review-schema-and-data-change',
                'severity': change.severity,
                'instructions': (
                    'Inspect generated Django makemigrations output against '
                    'the retained '
                    'schema; author and test any backfill/rename/reversal '
                    'explicitly. '
                    'Never auto-apply this proposal.'
                ),
            }
            for change in diff.changes
        ],
    }
