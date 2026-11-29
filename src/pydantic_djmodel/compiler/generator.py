"""Compile a Pydantic graph into static Django model source."""

from __future__ import annotations

import ast
import hashlib
import json
import platform

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from importlib import metadata
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ._version import VERSION
from .codec import encode
from .ir import TypeIR, model_graph
from .naming import stable_identifier, validate_identifier
from .profiles import FieldMapping, get_profile
from .strategies import FieldOverride, UnknownTypeStrategy


@dataclass(frozen=True, slots=True)
class GenerationConfig:
    """Configure the generated module and field mappings."""

    module_name: str
    app_label: str | None = None
    unknown_type_strategy: UnknownTypeStrategy = 'error'
    field_overrides: Mapping[str, FieldOverride] = field(default_factory=dict)
    mapping_profile: str = 'default'
    generator_commit: str | None = None
    source_metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class GeneratedModule:
    """Hold generated source, schema manifest, and digest."""

    source: str
    manifest: dict[str, Any]
    sha256: str

    def write(self, source_path: Path, manifest_path: Path) -> None:
        """Write the source and manifest to distinct paths."""
        if source_path.resolve() == manifest_path.resolve():
            raise ValueError('Source and manifest paths must differ')
        for path in (source_path, manifest_path):
            path.parent.mkdir(parents=True, exist_ok=True)
        _write_if_changed(source_path, self.source)
        _write_if_changed(
            manifest_path,
            json.dumps(self.manifest, indent=2, sort_keys=True) + '\n',
        )


def _write_if_changed(path: Path, content: str) -> None:
    if path.exists() and path.read_text(encoding='utf-8') == content:
        return
    temporary = path.with_suffix(f'{path.suffix}.tmp')
    temporary.write_text(content, encoding='utf-8')
    temporary.replace(path)


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(',', ':'), allow_nan=False
        ).encode()
    ).hexdigest()


def _version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _scalar(
    node: TypeIR,
    *,
    path: str,
    required: bool = True,
    default_kind: str = 'undefined',
    default_value: Any = None,
) -> str:
    options = []
    if (
        not required
        or node.nullable
        or (
            node.kind in {'string', 'bytes', 'uri'}
            and not dict(node.constraints).get('min_length')
        )
    ):
        options.append('blank=True')
    if node.nullable:
        options.append('null=True')
    if default_kind == 'literal' and not isinstance(
        default_value, dict | list
    ):
        options.append(f'default={default_value!r}')
    # Complex defaults and factories are evaluated only by the source Pydantic
    # model,
    # never imported or executed during Django startup/migration construction.
    constraints = dict(node.constraints)
    native = {
        'string': 'TextField',
        'integer': 'BigIntegerField',
        'boolean': 'BooleanField',
        'float': 'FloatField',
        'bytes': 'BinaryField',
        'date': 'DateField',
        'datetime': 'DateTimeField',
        'time': 'TimeField',
        'duration': 'DurationField',
        'uuid': 'UUIDField',
        'uri': 'TextField',
    }
    if (
        node.kind == 'string'
        and isinstance(constraints.get('max_length'), int)
        and constraints['max_length'] > 0
    ):
        native['string'] = 'CharField'
        options.insert(0, f'max_length={constraints["max_length"]}')
    if node.kind == 'decimal':
        digits, places = (
            constraints.get('max_digits'),
            constraints.get('decimal_places'),
        )
        if (
            not isinstance(digits, int)
            or not isinstance(places, int)
            or digits <= 0
            or not 0 <= places <= digits
        ):
            raise ValueError(
                f'{path}: Decimal requires explicit max_digits and '
                'decimal_places '
                'or a DecimalField override'
            )
        field_type = 'DecimalField'
        options[:0] = [f'max_digits={digits}', f'decimal_places={places}']
    elif node.kind in {'enum', 'literal'}:
        values = node.values
        if all(type(v) is str for v in values):
            field_type = 'CharField'
            options.insert(
                0, f'max_length={max(1, *(len(v) for v in values))}'
            )
        elif all(type(v) is int for v in values):
            field_type = 'BigIntegerField'
        elif all(type(v) is bool for v in values):
            field_type = 'BooleanField'
        else:
            raise ValueError(
                f'{path}: mixed or non-scalar literals require explicit JSON '
                'preservation'
            )
        options.append(f'choices={[(v, str(v)) for v in values]!r}')
    else:
        if node.kind not in native:
            raise ValueError(f'{path}: no scalar mapping for {node.kind}')
        field_type = native[node.kind]
    enforced = {
        k: encode(v)
        for k, v in constraints.items()
        if k
        in {
            'gt',
            'ge',
            'lt',
            'le',
            'multiple_of',
            'min_length',
            'max_length',
            'pattern',
        }
    }
    # CharField already provides max_length validation.
    if field_type == 'CharField':
        enforced.pop('max_length', None)
    if enforced:
        options.append(f'validators=[ScalarConstraints({enforced!r})]')
    return f'models.{field_type}({", ".join(options)})'


def generate_django_module(
    models: Sequence[type[BaseModel]], config: GenerationConfig
) -> GeneratedModule:
    """Exercise generate django module."""
    if not models:
        raise ValueError('At least one Pydantic model is required')
    if not config.module_name or any(
        not part.isidentifier() for part in config.module_name.split('.')
    ):
        raise ValueError('module_name must be a dotted Python identifier')
    if config.unknown_type_strategy not in {'error', 'json'}:
        raise ValueError('Unknown unknown_type_strategy')
    app = config.app_label or config.module_name.split('.')[0]
    validate_identifier(app, path='app_label', model=True)
    profile = get_profile(config.mapping_profile)
    irs = model_graph(models)
    by_id = {model.identity: model for model in irs}
    names = set()
    for model in irs:
        validate_identifier(model.target_name, path=model.identity, model=True)
        if model.target_name.lower() in names:
            raise ValueError(
                f'{model.identity}: Generated Django model names must be '
                'unique (case-insensitive)'
            )
        names.add(model.target_name.lower())
    known = {f'{m.identity}.{f.source_name}' for m in irs for f in m.fields}
    if set(config.field_overrides) - known:
        raise ValueError(
            'Unknown field override: '
            f'{sorted(set(config.field_overrides) - known)[0]}'
        )
    source_parts = [
        '"""Generated by pydantic-djmodel. Do not edit manually."""',
        '',
        'from django.db import models',
        'from pydantic_djmodel.validators import ScalarConstraints',
        '',
    ]
    bindings: dict[str, object] = {}
    tables: set[str] = set()
    model_manifests: list[dict[str, object]] = []

    def table(name: str) -> str:
        value = stable_identifier(f'{app}_{name}')
        if value in tables:
            raise ValueError(f'Generated table-name collision: {value}')
        tables.add(value)
        return value

    def meta(
        name: str,
        constraints: Sequence[str] = (),
        ordering: tuple[str, ...] | None = None,
    ) -> list[str]:
        lines = [
            '',
            '    class Meta:',
            f'        app_label = {app!r}',
            f'        db_table = {name!r}',
        ]
        if ordering:
            lines.append(f'        ordering = {ordering!r}')
        if constraints:
            lines.append('        constraints = [')
            lines.extend(f'            {item},' for item in constraints)
            lines.append('        ]')
        return lines

    for model in irs:
        used = set()
        for f in model.fields:
            override = config.field_overrides.get(
                f'{model.identity}.{f.source_name}'
            )
            target = (
                override.target_name
                if override and override.target_name
                else f.target_name
            )
            validate_identifier(
                target, path=f'{model.identity}.{f.source_name}'
            )
            if target in used:
                raise ValueError(
                    f'{model.identity}: Generated field-name collision: '
                    f'{target}'
                )
            used.add(target)
        lines = [
            f'class {model.target_name}(models.Model):',
            '    _djmodel_state = models.JSONField(default=dict, '
            'editable=False)',
        ]
        children, fields, constraints, mapped_fields = [], {}, [], []
        for original in model.fields:
            path = f'{model.identity}.{original.source_name}'
            override = config.field_overrides.get(path)
            f = (
                replace(original, target_name=override.target_name)
                if override and override.target_name
                else original
            )
            node = f.type_ir
            if node is None:
                raise ValueError(f'{path}: generated field is missing a type')
            if override and override.django_field:
                try:
                    expression = ast.parse(override.django_field, mode='eval')
                except SyntaxError as exc:
                    raise ValueError(
                        f'{path}: override must be one trusted field '
                        'expression'
                    ) from exc
                if not isinstance(expression.body, ast.Call):
                    raise ValueError(
                        f'{path}: override must be a field constructor'
                    )
                mapping = FieldMapping('custom', 'consumer-adapter-required')
            elif config.unknown_type_strategy == 'json' and f.kind not in {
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
                'enum',
                'literal',
            }:
                mapping = FieldMapping('json', 'tagged-value-v1')
            else:
                mapping = profile.select(model, f)
            if not isinstance(
                mapping, FieldMapping
            ) or mapping.strategy not in {
                'scalar',
                'owned',
                'ordered',
                'json',
                'custom',
            }:
                raise ValueError(f'{path}: unsupported mapping strategy')
            if (
                f.default_kind == 'unsupported'
                and mapping.strategy != 'custom'
            ):
                raise ValueError(
                    f'{path}: unsupported default requires an explicit '
                    'consumer adapter'
                )
            if (
                mapping.strategy == 'json'
                and mapping.preservation != 'tagged-value-v1'
            ):
                raise ValueError(
                    f'{path}: JSON mapping must select tagged-value-v1 '
                    'preservation'
                )
            binding: dict[str, Any] = {
                'target': f.target_name,
                'strategy': mapping.strategy,
                'kind': f.kind,
                'preservation': mapping.preservation,
            }
            if mapping.strategy == 'custom':
                if override is None or not override.django_field:
                    raise ValueError(
                        f'{path}: custom strategy requires an explicit field '
                        'expression'
                    )
                rendered = override.django_field
            elif mapping.strategy == 'scalar':
                rendered = _scalar(
                    node,
                    path=path,
                    required=f.required,
                    default_kind=f.default_kind,
                    default_value=f.default_value,
                )
                for key, bound in f.constraints:
                    lookup = {
                        'ge': 'gte',
                        'gt': 'gt',
                        'le': 'lte',
                        'lt': 'lt',
                    }.get(key)
                    if lookup and f.kind in {
                        'integer',
                        'float',
                        'decimal',
                        'date',
                        'datetime',
                        'time',
                        'duration',
                    }:
                        name = stable_identifier(
                            f'{app}_{model.target_name}_{f.target_name}_{key}',
                            limit=30,
                        )
                        bound = (
                            str(bound)
                            if type(bound).__name__
                            in {
                                'Decimal',
                                'date',
                                'datetime',
                                'time',
                                'timedelta',
                            }
                            else bound
                        )
                        constraints.append(
                            f'models.CheckConstraint(condition=models.Q('
                            f'{f.target_name}__{lookup}={bound!r}), '
                            f'name={name!r})'
                        )
            elif mapping.strategy == 'json':
                rendered = (
                    'models.JSONField(blank=True, null=True)'
                    if f.nullable
                    else 'models.JSONField(blank=True)'
                )
            elif mapping.strategy == 'owned':
                if f.kind != 'model':
                    raise ValueError(
                        f'{path}: owned strategy requires a model'
                    )
                binding['reference'] = node.reference
                if node.reference is None:
                    raise ValueError(f'{path}: missing owned model identity')
                target = by_id[node.reference].target_name
                rendered = (
                    f'models.OneToOneField({f"{app}.{target}"!r}, '
                    "on_delete=models.PROTECT, related_name='+', "
                    f'null={f.nullable!r}, '
                    f'blank={not f.required or f.nullable!r})'
                )
                if f.target_name + '_id' in used:
                    raise ValueError(f'{path}: foreign-key attname collision')
            elif mapping.strategy == 'ordered':
                if f.kind != 'list' or len(node.children) != 1:
                    raise ValueError(
                        f'{path}: ordered strategy requires a typed list'
                    )
                item = node.children[0]
                child_name = (
                    model.target_name
                    + ''.join(
                        part.title() for part in f.target_name.split('_')
                    )
                    + 'Item'
                )
                if child_name.lower() in names:
                    raise ValueError(
                        f'{path}: generated child model-name collision'
                    )
                names.add(child_name.lower())
                related = 'djmodel_' + f.target_name
                if related in used:
                    raise ValueError(
                        f'{path}: generated reverse relation collision'
                    )
                binding.update(
                    {
                        'child': child_name,
                        'related': related,
                        'item_kind': item.kind,
                    }
                )
                if item.kind == 'model':
                    binding['reference'] = item.reference
                    if item.reference is None:
                        raise ValueError(
                            f'{path}: missing item model identity'
                        )
                    target = by_id[item.reference].target_name
                    value = (
                        f'models.OneToOneField({f"{app}.{target}"!r}, '
                        "on_delete=models.PROTECT, related_name='+', "
                        f'null={item.nullable!r}, blank={item.nullable!r})'
                    )
                else:
                    value = _scalar(item, path=path + '[]')
                child = [
                    f'class {child_name}(models.Model):',
                    '    parent = '
                    f'models.ForeignKey({f"{app}.{model.target_name}"!r}, '
                    f'on_delete=models.CASCADE, related_name={related!r})',
                    '    ordinal = models.PositiveIntegerField()',
                    '    _djmodel_value = models.JSONField(null=True, '
                    'blank=True, editable=False)',
                    f'    value = {value}',
                ]
                name = stable_identifier(
                    f'{app}_{child_name}_ordinal', limit=30
                )
                child += meta(
                    table(child_name),
                    [
                        "models.UniqueConstraint(fields=('parent', "
                        f"'ordinal'), name={name!r})"
                    ],
                    ('ordinal',),
                )
                children.append('\n'.join(child))
                rendered = None
            if rendered:
                lines.append(f'    {f.target_name} = {rendered}')
            fields[f.source_name] = binding
            mapped_fields.append({**f.as_dict(), 'mapping': binding})
        table_name = table(model.target_name)
        lines += meta(table_name, constraints)
        source_parts += ['\n'.join(lines), '', *[c + '\n' for c in children]]
        bindings[model.identity] = {
            'target': model.target_name,
            'fields': fields,
            'schema_sha256': _hash(model.as_dict()),
        }
        model_manifests.append(
            {
                **model.as_dict(),
                'fields': mapped_fields,
                'db_table': table_name,
            }
        )
    module_binding = {
        'schema_version': '1.0.0',
        'app_label': app,
        'models': bindings,
    }
    source_parts += [f'DJMODEL_BINDING = {module_binding!r}']
    source = '\n'.join(source_parts).rstrip() + '\n'
    if 'ScalarConstraints(' not in source:
        source = source.replace(
            'from pydantic_djmodel.validators import ScalarConstraints\n', ''
        )
    ast.parse(source)
    digest = hashlib.sha256(source.encode()).hexdigest()
    config_manifest = {
        'module_name': config.module_name,
        'app_label': config.app_label,
        'unknown_type_strategy': config.unknown_type_strategy,
        'mapping_profile': config.mapping_profile,
        'generator_commit': config.generator_commit,
        'source_metadata': dict(config.source_metadata),
        'field_overrides': {
            k: asdict(v) for k, v in sorted(config.field_overrides.items())
        },
    }
    manifest: dict[str, Any] = {
        'schema_version': '3.0.0',
        'generator_version': VERSION,
        'generator_commit': config.generator_commit,
        'versions': {
            'python': platform.python_version(),
            'django': _version('Django'),
            'pydantic': _version('pydantic'),
        },
        'mapping_profile': {'name': profile.name, 'version': profile.version},
        'source_metadata': dict(config.source_metadata),
        'configuration': config_manifest,
        'configuration_sha256': _hash(config_manifest),
        'input_schema_sha256': _hash(model_manifests),
        'models': model_manifests,
        'source_sha256': digest,
        'binding_sha256': _hash(module_binding),
    }
    return GeneratedModule(source, manifest, digest)
