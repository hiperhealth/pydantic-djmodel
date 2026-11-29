"""Run the static compiler CLI with trusted Python inputs."""

from __future__ import annotations

import argparse
import importlib
import json
import sys

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .diff import diff_manifests, migration_proposal
from .generator import (
    GeneratedModule,
    GenerationConfig,
    generate_django_module,
)
from .ir import model_graph
from .strategies import FieldOverride


class OverrideConfig(BaseModel):
    """Describe a field override accepted by the compiler."""

    model_config = ConfigDict(extra='forbid')
    target_name: str | None = None
    django_field: str | None = None


class CLIConfig(BaseModel):
    """Describe a source-generation configuration file."""

    model_config = ConfigDict(extra='forbid', strict=True)
    schema_version: Literal['1.0.0'] = '1.0.0'
    models: list[str] = Field(min_length=1)
    module_name: str
    app_label: str | None = None
    source: str
    manifest: str
    mapping_profile: str = 'default'
    unknown_type_strategy: Literal['error', 'json'] = 'error'
    generator_commit: str | None = None
    source_metadata: dict[str, object] = Field(default_factory=dict)
    field_overrides: dict[str, OverrideConfig] = Field(default_factory=dict)
    plugins: list[str] = Field(default_factory=list)


def load_symbol(path: str) -> type[BaseModel]:
    """Resolve a trusted module and class name."""
    module, separator, attribute = path.partition(':')
    if not separator or not module or not attribute:
        raise ValueError('Model must use importable module:Class syntax')
    value = importlib.import_module(module)
    for part in attribute.split('.'):
        if not part.isidentifier() or part.startswith('_'):
            raise ValueError('Invalid model symbol')
        value = getattr(value, part)
    if not isinstance(value, type) or not issubclass(value, BaseModel):
        raise ValueError(f'{path}: expected a Pydantic model class')
    return value


def _load(path: Path) -> tuple[GeneratedModule, Path, Path]:
    import tomllib

    config = CLIConfig.model_validate(tomllib.loads(path.read_text()))
    if config.schema_version != '1.0.0':
        raise ValueError('Unsupported configuration schema version')
    for module in config.plugins:
        importlib.import_module(module)
    generated = generate_django_module(
        [load_symbol(p) for p in config.models],
        GenerationConfig(
            module_name=config.module_name,
            app_label=config.app_label,
            mapping_profile=config.mapping_profile,
            unknown_type_strategy=config.unknown_type_strategy,
            generator_commit=config.generator_commit,
            source_metadata=config.source_metadata,
            field_overrides={
                k: FieldOverride(**v.model_dump())
                for k, v in config.field_overrides.items()
            },
        ),
    )
    source, manifest = (
        path.parent / config.source,
        path.parent / config.manifest,
    )
    if source.resolve() == manifest.resolve() or path.resolve() in {
        source.resolve(),
        manifest.resolve(),
    }:
        raise ValueError('Config/source/manifest paths must be distinct')
    return generated, source, manifest


def main(argv: list[str] | None = None) -> int:
    """Run a static compiler command."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('inspect').add_argument('model')
    sub.add_parser('schema')
    for command in ('generate', 'check', 'diff'):
        sub.add_parser(command).add_argument(
            '--config', type=Path, required=True
        )
    args = parser.parse_args(argv)
    try:
        if args.command == 'schema':
            print(
                json.dumps(
                    CLIConfig.model_json_schema(), indent=2, sort_keys=True
                )
            )
            return 0
        if args.command == 'inspect':
            print(
                json.dumps(
                    [
                        m.as_dict()
                        for m in model_graph([load_symbol(args.model)])
                    ],
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0
        generated, source, manifest = _load(args.config)
        if args.command == 'generate':
            generated.write(source, manifest)
            return 0
        if args.command == 'check':
            expected_manifest = (
                json.dumps(generated.manifest, indent=2, sort_keys=True) + '\n'
            )
            if (
                not source.is_file()
                or not manifest.is_file()
                or source.read_text() != generated.source
                or manifest.read_text() != expected_manifest
            ):
                print(
                    'Generated artifacts are missing or stale.',
                    file=sys.stderr,
                )
                return 1
            return 0
        previous = (
            json.loads(manifest.read_text())
            if manifest.exists()
            else {'models': []}
        )
        diff = diff_manifests(previous, generated.manifest)
        print(json.dumps(migration_proposal(diff), indent=2, sort_keys=True))
        return 1 if diff.changes else 0
    except (
        ValueError,
        TypeError,
        OSError,
        ImportError,
        AttributeError,
    ) as exc:
        # Model validation errors may contain data; configs/models here are
        # trusted
        # development inputs only, never patient payloads.
        print(f'pydantic-djmodel: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
