"""Deterministic Pydantic-to-Django source generation."""

from ._version import VERSION
from .diff import ManifestDiff, SchemaChange, diff_manifests
from .generator import (
    GeneratedModule,
    GenerationConfig,
    generate_django_module,
)
from .ir import (
    ExternalReference,
    FieldIR,
    ModelIR,
    TypeIR,
    build_model_ir,
    model_graph,
)
from .mapping import Mapper
from .profiles import FieldMapping, MappingProfile, register_profile
from .strategies import FieldOverride

__version__ = VERSION

__all__ = [
    'ExternalReference',
    'FieldIR',
    'FieldMapping',
    'FieldOverride',
    'GeneratedModule',
    'GenerationConfig',
    'ManifestDiff',
    'Mapper',
    'MappingProfile',
    'ModelIR',
    'SchemaChange',
    'TypeIR',
    'build_model_ir',
    'diff_manifests',
    'generate_django_module',
    'model_graph',
    'register_profile',
]
