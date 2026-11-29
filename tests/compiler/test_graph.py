"""Verify graph compilation and schema change detection."""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys

from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

import pytest

from pydantic import BaseModel, ConfigDict, Field, create_model
from pydantic_djmodel.compiler import (
    FieldMapping,
    FieldOverride,
    GenerationConfig,
    MappingProfile,
    build_model_ir,
    diff_manifests,
    generate_django_module,
    model_graph,
    register_profile,
)
from pydantic_djmodel.compiler.cli import CLIConfig, main
from pydantic_djmodel.compiler.diff import migration_proposal
from pydantic_djmodel.compiler.naming import stable_identifier

FIXTURES = Path(__file__).parent / 'fixtures'
sys.path.insert(0, str(FIXTURES))
from sample_schema import Sample  # noqa: E402


def test_graph_is_dependency_first_and_stable_with_recursive_back_edges() -> (
    None
):
    """Graph is dependency first and stable with recursive back edges."""
    graph = model_graph([Sample])
    names = [m.source_name for m in graph]
    assert names.index('Component') < names.index('Sample')
    assert names.count('Node') == 1
    assert graph == model_graph([Sample, Sample])
    node = next(m for m in graph if m.source_name == 'Node')
    assert node.fields[1].type_ir is not None
    assert node.fields[1].type_ir.reference == 'sample_schema.Node'
    assert node.fields[1].nullable
    sample = next(m for m in graph if m.source_name == 'Sample')
    fields = {f.source_name: f for f in sample.fields}
    assert fields['externalId'].serialization_alias == 'externalID'
    assert fields['title'].validation_alias == [['title'], ['label', 'text']]
    assert fields['choice'].discriminator == 'kind'
    assert fields['choice'].type_ir is not None
    assert len(fields['choice'].type_ir.children) == 2
    assert fields['external'].type_ir is not None
    assert fields['external'].type_ir.external_namespace == 'example:v1'
    assert fields['counts'].type_ir is not None
    assert dict(fields['counts'].type_ir.children[0].constraints) == {'ge': 0}
    assert sample.validators
    assert 'function-after' in dict(sample.metadata)['core_schema_types']
    json.dumps([m.as_dict() for m in graph], allow_nan=False)


def test_static_golden_source_and_provenance() -> None:
    """Static golden source and provenance."""
    config = GenerationConfig(
        module_name='generated_app.models',
        app_label='generated_app',
        mapping_profile='preserve',
        generator_commit='synthetic-compiler-revision',
        source_metadata={'schema': 'sample/1'},
    )
    generated = generate_django_module([Sample], config)
    # Pydantic's internal validation fingerprint can vary by version.
    golden = (FIXTURES / 'golden_models.py.txt').read_text()
    pattern = r"'schema_sha256': '[0-9a-f]{64}'"
    assert re.sub(pattern, 'fingerprint', generated.source) == re.sub(
        pattern, 'fingerprint', golden
    )
    assert generated == generate_django_module([Sample], config)
    assert (
        generated.manifest['generator_commit'] == 'synthetic-compiler-revision'
    )
    assert generated.manifest['mapping_profile'] == {
        'name': 'preserve',
        'version': '1.0.0',
    }
    assert generated.manifest['versions']['python']
    assert generated.manifest['source_metadata'] == {'schema': 'sample/1'}


def test_generation_never_initializes_django() -> None:
    """Generation never initializes django."""
    result = subprocess.run(
        [
            sys.executable,
            '-c',
            'from pydantic import BaseModel; from pydantic_djmodel.compiler '
            'import *; '
            'from django.conf import settings; '
            "M=type('M',(BaseModel,),{'__annotations__':{'value':int}}); "
            'generate_django_module([M],'
            "GenerationConfig(module_name='example.models')); "
            'assert not settings.configured',
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_profile_hook_and_fail_closed_strategy() -> None:
    """Profile hook and fail closed strategy."""

    class Values(BaseModel):
        values: dict[str, int]

    register_profile(
        MappingProfile(
            'example_test',
            '1.0.0',
            lambda model, field: FieldMapping('json', 'tagged-value-v1'),
        )
    )
    generated = generate_django_module(
        [Values],
        GenerationConfig('example.models', mapping_profile='example_test'),
    )
    assert 'models.JSONField' in generated.source
    with pytest.raises(ValueError, match='already registered'):
        register_profile(
            MappingProfile(
                'example_test', '2.0', lambda m, f: FieldMapping('json')
            )
        )
    register_profile(
        MappingProfile(
            'invalid_test', '1.0.0', lambda m, f: FieldMapping('unsupported')
        )
    )
    with pytest.raises(ValueError, match='unsupported mapping strategy'):
        generate_django_module(
            [Values],
            GenerationConfig('example.models', mapping_profile='invalid_test'),
        )
    with pytest.raises(ValueError, match='Unknown mapping profile'):
        generate_django_module(
            [Values],
            GenerationConfig('example.models', mapping_profile='missing'),
        )
    with pytest.raises(ValueError, match='unknown_type_strategy'):
        generate_django_module(
            [Values],
            GenerationConfig(
                'example.models',
                unknown_type_strategy='guess',  # type: ignore[arg-type]
            ),
        )


def test_constraints_defaults_and_unknown_diagnostics() -> None:
    """Constraints defaults and unknown diagnostics."""

    class Scalars(BaseModel):
        amount: Decimal = Field(
            max_digits=8, decimal_places=3, gt=Decimal('0.1')
        )
        size: Annotated[int, Field(ge=0, le=100, multiple_of=2)] = 2
        kind: Literal[1, 2]
        texts: list[str] = Field(default_factory=list)

    generated = generate_django_module(
        [Scalars], GenerationConfig('example.models')
    )
    assert 'DecimalField(max_digits=8, decimal_places=3' in generated.source
    assert 'models.CheckConstraint' in generated.source
    assert 'models.PositiveIntegerField' in generated.source

    class Imprecise(BaseModel):
        amount: Decimal

    with pytest.raises(
        ValueError, match=r'Imprecise\.amount: Decimal requires'
    ):
        generate_django_module([Imprecise], GenerationConfig('example.models'))

    class Opaque(BaseModel):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        value: complex

    with pytest.raises(ValueError, match=r'Opaque\.value'):
        generate_django_module([Opaque], GenerationConfig('example.models'))

    class Unresolved(BaseModel):
        value: MissingSymbol  # type: ignore[name-defined]  # noqa: F821

    with pytest.raises(ValueError, match='Unresolved: unresolved'):
        build_model_ir(Unresolved)


def test_name_collisions_and_invalid_overrides() -> None:
    """Name collisions and invalid overrides."""

    class Collision(BaseModel):
        externalId: str
        external_id: str

    with pytest.raises(ValueError, match='field-name collision'):
        build_model_ir(Collision)
    first = create_model('Example', __module__='one', value=(str, ...))
    second = create_model('example', __module__='two', value=(str, ...))
    with pytest.raises(ValueError, match='case-insensitive'):
        generate_django_module(
            [first, second], GenerationConfig('example.models')
        )

    class Reserved(BaseModel):
        id: str

    with pytest.raises(ValueError, match='reserved Django field'):
        generate_django_module([Reserved], GenerationConfig('example.models'))
    key = f'{Reserved.__module__}.{Reserved.__qualname__}.id'
    generated = generate_django_module(
        [Reserved],
        GenerationConfig(
            'example.models',
            field_overrides={key: FieldOverride(target_name='identifier')},
        ),
    )
    assert 'identifier = models.TextField' in generated.source
    with pytest.raises(ValueError, match='invalid generated identifier'):
        generate_django_module(
            [Reserved],
            GenerationConfig(
                'example.models',
                field_overrides={key: FieldOverride(target_name='bad-name')},
            ),
        )
    assert len(stable_identifier('large' * 50, limit=30)) == 30
    assert stable_identifier('large' * 50) != stable_identifier(
        'large' * 49 + 'other'
    )


def test_relationship_constraint_rename_and_proposal_diffs() -> None:
    """Relationship constraint rename and proposal diffs."""
    generated = generate_django_module(
        [Sample],
        GenerationConfig('example.models', mapping_profile='preserve'),
    )
    assert not diff_manifests(generated.manifest, generated.manifest).changes
    changed = copy.deepcopy(generated.manifest)
    model = changed['models'][-1]
    model['fields'][0]['target_name'] = 'renamed'
    model['fields'][1]['constraints'] = [['max_length', 4]]
    model['fields'][2]['mapping']['strategy'] = 'json'
    model['db_table'] = 'changed_table'
    diff = diff_manifests(generated.manifest, changed)
    assert {c.severity for c in diff.changes} == {
        'ambiguous',
        'data-migration-required',
    }
    proposal = migration_proposal(diff)
    assert proposal['applies_migrations'] is False
    assert proposal['requires_human_approval'] is True
    proposals = proposal['proposals']
    assert isinstance(proposals, list)
    assert any(item['action'] == 'review-rename' for item in proposals)
    assert proposal == migration_proposal(diff)
    duplicate = copy.deepcopy(generated.manifest)
    duplicate['models'].append(duplicate['models'][0])
    with pytest.raises(ValueError, match='Duplicate manifest model'):
        diff_manifests(generated.manifest, duplicate)


def test_cli_inspect_generate_check_diff_and_config_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Cli inspect generate check diff and config validation."""
    config = tmp_path / 'generation.toml'
    config.write_text(
        'models = ["sample_schema:Sample"]\nmodule_name = '
        '"generated_app.models"\n'
        'app_label = "generated_app"\n'
        'mapping_profile = "preserve"\nsource = "models.py"\nmanifest = '
        '"manifest.json"\n'
    )
    args = ['--config', str(config)]
    assert main(['inspect', 'sample_schema:Sample']) == 0
    assert main(['check', *args]) == 1
    assert main(['generate', *args]) == 0
    assert main(['check', *args]) == 0
    assert main(['diff', *args]) == 0
    assert CLIConfig.model_json_schema() == json.loads(
        files('pydantic_djmodel.compiler')
        .joinpath('config.schema.json')
        .read_text()
    )
    (tmp_path / 'models.py').write_text('# stale\n')
    assert main(['check', *args]) == 1
    assert main(['generate', *args]) == 0
    assert main(['check', *args]) == 0
    with config.open('a') as stream:
        stream.write('typo = true\n')
    assert main(['generate', *args]) == 2
    assert main(['inspect', 'missing.module:Thing']) == 2
    capsys.readouterr()


def test_nested_discriminator_external_null_and_policy_rejection() -> None:
    """Nested discriminator external null and policy rejection."""
    from pydantic_djmodel.compiler import ExternalReference
    from sample_schema import NumberChoice, TextChoice

    class Marked(BaseModel):
        reference: Annotated[str | None, ExternalReference('example:v1')] = (
            None
        )
        choices: list[
            Annotated[TextChoice | NumberChoice, Field(discriminator='kind')]
        ]
        literal: Literal['a', 1, None]

    ir = build_model_ir(Marked)
    assert ir.fields[0].kind == 'external'
    assert ir.fields[0].type_ir is not None
    assert ir.fields[0].type_ir.external_namespace == 'example:v1'
    assert ir.fields[0].nullable
    assert ir.fields[1].type_ir is not None
    assert ir.fields[1].type_ir.children[0].discriminator == 'kind'
    generated = generate_django_module(
        [Marked],
        GenerationConfig('example.models', mapping_profile='preserve'),
    )
    assert [
        f['mapping']['strategy']
        for f in generated.manifest['models'][-1]['fields']
    ] == [
        'json',
        'json',
        'json',
    ]
    register_profile(
        MappingProfile(
            'custom_without_expression',
            '1.0.0',
            lambda m, f: FieldMapping('custom'),
        )
    )
    with pytest.raises(ValueError, match='custom strategy requires'):
        generate_django_module(
            [Marked],
            GenerationConfig(
                'example.models', mapping_profile='custom_without_expression'
            ),
        )


def test_factory_defaults_are_recorded_but_not_executed() -> None:
    """Factory defaults are recorded but not executed."""
    calls = []

    def factory() -> str:
        calls.append(True)
        return 'synthetic'

    class WithFactory(BaseModel):
        value: str = Field(default_factory=factory)

    generated = generate_django_module(
        [WithFactory], GenerationConfig('example.models')
    )
    assert calls == []
    assert (
        generated.manifest['models'][0]['fields'][0]['default_kind']
        == 'source-factory'
    )
    assert 'default=factory' not in generated.source


def test_mutually_recursive_graphs_and_source_order_are_stable() -> None:
    """Mutually recursive graphs and source order are stable."""

    class Left(BaseModel):
        right: Right | None = None

    class Right(BaseModel):
        left: Left | None = None

    Left.model_rebuild()
    config = GenerationConfig('example.models')
    assert generate_django_module(
        [Left, Right], config
    ) == generate_django_module([Right, Left], config)


def test_only_additive_field_diff_and_removed_model_are_classified() -> None:
    """Only additive field diff and removed model are classified."""

    class One(BaseModel):
        value: str

    manifest = generate_django_module(
        [One], GenerationConfig('example.models')
    ).manifest
    changed = copy.deepcopy(manifest)
    changed['models'][0]['fields'].append(
        {'source_name': 'optional', 'required': False, 'nullable': True}
    )
    assert diff_manifests(manifest, changed).changes[0].severity == 'additive'
    removed = copy.deepcopy(manifest)
    removed['models'] = []
    assert diff_manifests(manifest, removed).has_destructive_changes


def test_temporal_and_uri_constraints_are_inspected_and_rendered() -> None:
    """Temporal and uri constraints are inspected and rendered."""
    from datetime import date

    from pydantic import HttpUrl

    class Constrained(BaseModel):
        born: date = Field(gt=date(2000, 1, 1))
        address: HttpUrl
        nothing: Literal[None]

    ir = build_model_ir(Constrained)
    assert dict(ir.fields[0].constraints)['gt'] == date(2000, 1, 1)
    assert dict(ir.fields[1].constraints)['allowed_schemes'] == [
        'http',
        'https',
    ]
    assert ir.fields[2].nullable
    generated = generate_django_module(
        [Constrained],
        GenerationConfig('example.models', mapping_profile='preserve'),
    )
    assert "born__gt='2000-01-01'" in generated.source
    assert (
        'nothing = models.JSONField(blank=True, null=True)' in generated.source
    )
    json.dumps(generated.manifest, allow_nan=False)
