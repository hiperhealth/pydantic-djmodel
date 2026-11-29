"""Serializable, recursive Pydantic schema graph; never initializes Django."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import types

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import (
    Annotated,
    Any,
    ForwardRef,
    Literal,
    Union,
    cast,
    get_args,
    get_origin,
)
from uuid import UUID

from pydantic import AliasChoices, AliasPath, AnyUrl, BaseModel, TypeAdapter

from .naming import camel_to_snake


@dataclass(frozen=True, slots=True)
class ExternalReference:
    """Consumer marker for a value reference, never an implicit database FK."""

    namespace: str


@dataclass(frozen=True, slots=True)
class TypeIR:
    """Describe a field type and any nested type alternatives."""

    kind: str
    annotation: str
    nullable: bool = False
    children: tuple[TypeIR, ...] = ()
    reference: str | None = None
    values: tuple[Any, ...] = ()
    constraints: tuple[tuple[str, Any], ...] = ()
    external_namespace: str | None = None
    discriminator: str | None = None


@dataclass(frozen=True, slots=True)
class FieldIR:
    """Capture the input and generated field metadata."""

    source_name: str
    target_name: str
    alias: str | None
    annotation: str
    kind: str
    required: bool
    nullable: bool
    default_kind: str
    default_value: Any
    constraints: tuple[tuple[str, Any], ...]
    enum_values: tuple[Any, ...] = ()
    serialization_alias: str | None = None
    validation_alias: Any = None
    discriminator: str | None = None
    type_ir: TypeIR | None = None
    metadata: tuple[tuple[str, Any], ...] = ()

    def as_dict(self) -> dict[str, object]:
        """Return the change or schema as serializable data."""
        return cast(dict[str, object], _jsonable(asdict(self)))


@dataclass(frozen=True, slots=True)
class ModelIR:
    """Capture a model and its fields in the compiler graph."""

    source_module: str
    source_name: str
    target_name: str
    fields: tuple[FieldIR, ...]
    validators: tuple[tuple[str, str], ...] = ()
    metadata: tuple[tuple[str, Any], ...] = ()

    @property
    def identity(self) -> str:
        """Return the qualified source model identity."""
        return f'{self.source_module}.{self.source_name}'

    def as_dict(self) -> dict[str, object]:
        """Return the change or schema as serializable data."""
        return cast(dict[str, object], _jsonable(asdict(self)))


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal | date | time | timedelta | UUID):
        from .codec import encode

        return encode(value)
    if isinstance(value, tuple | list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _is_subclass(value: Any, expected: type) -> bool:
    return isinstance(value, type) and issubclass(value, expected)


def _type_name(value: Any) -> str:
    if get_origin(value) is Annotated:
        return _type_name(get_args(value)[0])
    if get_origin(value):
        origin = get_origin(value)
        arguments = ','.join(_type_name(v) for v in get_args(value))
        return f'{getattr(origin, "__name__", str(origin))}[{arguments}]'
    if value is Ellipsis:
        return '...'
    if isinstance(value, ForwardRef):
        return value.__forward_arg__
    if isinstance(value, type):
        return f'{value.__module__}.{value.__qualname__}'
    return str(value)


def _constraints(metadata: Any) -> tuple[tuple[str, Any], ...]:
    values: dict[str, Any] = {}
    for item in metadata:
        if getattr(item, 'metadata', None):
            values.update(_constraints(item.metadata))
        for name in (
            'ge',
            'gt',
            'le',
            'lt',
            'min_length',
            'max_length',
            'multiple_of',
            'pattern',
            'max_digits',
            'decimal_places',
            'strict',
            'allow_inf_nan',
            'strip_whitespace',
            'to_lower',
            'to_upper',
        ):
            value = getattr(item, name, None)
            if value is not None:
                if not isinstance(
                    value,
                    str
                    | int
                    | float
                    | Decimal
                    | bool
                    | date
                    | time
                    | timedelta,
                ):
                    raise ValueError(
                        f'Unsupported constraint {name}: '
                        f'{type(value).__name__}'
                    )
                values[name] = value
    return tuple(sorted(values.items()))


def inspect_type(
    annotation: Any, *, path: str, metadata: tuple[object, ...] = ()
) -> TypeIR:
    """Preserve every type alternative and reference."""
    if get_origin(annotation) is Annotated:
        annotation, *extra = get_args(annotation)
        metadata = (*metadata, *extra)
    try:
        constraints = _constraints(metadata)
    except ValueError as exc:
        raise ValueError(f'{path}: {exc}') from exc
    discriminator = next(
        (
            getattr(m, 'discriminator', None)
            for m in metadata
            if getattr(m, 'discriminator', None) is not None
        ),
        None,
    )
    if discriminator is not None and not isinstance(discriminator, str):
        raise ValueError(
            f'{path}: callable discriminator requires an explicit adapter'
        )
    external = next(
        (m for m in metadata if isinstance(m, ExternalReference)), None
    )
    name = _type_name(annotation)
    origin = get_origin(annotation)
    args = get_args(annotation)
    if isinstance(annotation, ForwardRef | str):
        raise ValueError(
            f'{path}: unresolved forward reference {name}; call '
            'model_rebuild first'
        )
    if origin in (Union, types.UnionType):
        nullable = type(None) in args
        remaining = [v for v in args if v is not type(None)]
        children = tuple(
            inspect_type(v, path=f'{path}|{i}')
            for i, v in enumerate(remaining)
        )
        if len(children) == 1:
            result = replace(
                children[0],
                nullable=nullable,
                constraints=constraints or children[0].constraints,
            )
        else:
            result = TypeIR(
                'union',
                name,
                nullable,
                children,
                constraints=constraints,
                discriminator=discriminator,
            )
        if external:
            result = replace(
                result,
                kind='external',
                children=(result,),
                external_namespace=external.namespace,
            )
        return result
    scalar_types = {
        str: 'string',
        int: 'integer',
        bool: 'boolean',
        float: 'float',
        bytes: 'bytes',
        date: 'date',
        datetime: 'datetime',
        time: 'time',
        timedelta: 'duration',
        Decimal: 'decimal',
        UUID: 'uuid',
        type(None): 'null',
    }
    if annotation in scalar_types:
        result = TypeIR(
            scalar_types[annotation],
            name,
            nullable=annotation is type(None),
            constraints=constraints,
        )
    elif _is_subclass(annotation, AnyUrl):

        def uri_constraints(schema: object) -> dict[str, Any]:
            if isinstance(schema, dict):
                if schema.get('type') == 'url':
                    return {k: v for k, v in schema.items() if k != 'type'}
                for child in schema.values():
                    found = uri_constraints(child)
                    if found:
                        return found
            return {}

        uri = uri_constraints(TypeAdapter(annotation).core_schema)
        result = TypeIR(
            'uri',
            name,
            constraints=tuple(sorted({**uri, **dict(constraints)}.items())),
        )
    elif origin is Literal or _is_subclass(annotation, Enum):
        values = (
            args
            if origin is Literal
            else tuple(member.value for member in annotation)
        )
        if not values or any(
            type(v) not in (str, int, bool, float, type(None)) for v in values
        ):
            raise ValueError(f'{path}: unsupported literal/enum values')
        result = TypeIR(
            'literal' if origin is Literal else 'enum',
            name,
            nullable=any(v is None for v in values),
            values=values,
            constraints=constraints,
        )
    elif _is_subclass(annotation, BaseModel):
        result = TypeIR('model', name, reference=name, constraints=constraints)
    elif origin in (list, tuple, set, frozenset, dict):
        if not args:
            raise ValueError(
                f'{path}: collection requires concrete element types'
            )
        kinds = {
            list: 'list',
            tuple: 'tuple',
            set: 'set',
            frozenset: 'frozenset',
            dict: 'dictionary',
        }
        children = tuple(
            inspect_type(v, path=f'{path}[{i}]')
            for i, v in enumerate(args)
            if v is not Ellipsis
        )
        result = TypeIR(
            kinds[origin], name, children=children, constraints=constraints
        )
    else:
        result = TypeIR('unknown', name, constraints=constraints)
    if external:
        result = replace(
            result,
            kind='external',
            children=(result,),
            external_namespace=external.namespace,
        )
    return result


def _default(info: Any) -> tuple[str, Any]:
    if info.is_required():
        return 'undefined', None
    if info.default_factory is not None:
        factory = info.default_factory
        if factory in (dict, list, set, tuple, frozenset):
            return 'factory', factory.__name__
        return 'source-factory', _type_name(factory) if isinstance(
            factory, type
        ) else f'{factory.__module__}.{factory.__qualname__}'
    from .codec import encode

    try:
        return 'literal', encode(info.default)
    except ValueError:
        return 'unsupported', _type_name(type(info.default))


def _callable_hash(function: Any) -> str:
    try:
        source = inspect.getsource(function)
    except (OSError, TypeError):
        return 'source-unavailable'
    return hashlib.sha256(source.encode()).hexdigest()


def _core_fingerprint(schema: Any) -> str:
    """Fingerprint a schema independently of process addresses."""
    from .codec import encode

    def normalize(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: (
                    re.sub(r':\d+(?=[,\]\s]|$)', '', item)
                    if key in {'ref', 'schema_ref'} and isinstance(item, str)
                    else normalize(item)
                )
                for key, item in sorted(value.items())
                if key != 'metadata'
            }
        if isinstance(value, list | tuple):
            return [normalize(item) for item in value]
        if isinstance(value, type):
            return {'class': f'{value.__module__}.{value.__qualname__}'}
        if callable(value):
            module = getattr(value, '__module__', '')
            name = getattr(value, '__qualname__', type(value).__qualname__)
            return {
                'callable': f'{module}.{name}',
                'source_sha256': _callable_hash(value),
            }
        if isinstance(value, str):
            return value
        if isinstance(value, re.Pattern):
            return {'pattern': value.pattern, 'flags': value.flags}
        try:
            return encode(value)
        except ValueError:
            return {'unsupported_type': _type_name(type(value))}

    return hashlib.sha256(
        json.dumps(
            normalize(schema),
            sort_keys=True,
            separators=(',', ':'),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def build_model_ir(
    model: type[BaseModel], *, target_name: str | None = None
) -> ModelIR:
    """Inspect a Pydantic model before Django generation."""
    if not _is_subclass(model, BaseModel):
        raise TypeError('model must be a Pydantic BaseModel class')
    identity = f'{model.__module__}.{model.__qualname__}'
    if not model.__pydantic_complete__:
        raise ValueError(
            f'{identity}: unresolved schema; call model_rebuild first'
        )
    if model.__pydantic_root_model__:
        raise ValueError(
            f'{identity}: RootModel requires an explicit consumer adapter'
        )
    if model.model_config.get('extra') == 'allow':
        raise ValueError(
            f"{identity}: extra='allow' requires an explicit consumer adapter"
        )
    fields = []
    used = set()
    for name, info in model.model_fields.items():
        path = f'{identity}.{name}'
        node = inspect_type(
            info.annotation, path=path, metadata=tuple(info.metadata)
        )
        target = camel_to_snake(name)
        if target in used:
            raise ValueError(
                f'{path}: Generated field-name collision: {target}'
            )
        used.add(target)
        if info.exclude or getattr(info, 'exclude_if', None) or info.init_var:
            raise ValueError(
                f'{path}: excluded/conditional/init-only fields require an '
                'explicit adapter'
            )
        discriminator = info.discriminator
        if discriminator is not None and not isinstance(discriminator, str):
            raise ValueError(
                f'{path}: callable discriminator requires an explicit adapter'
            )
        if discriminator is not None:
            node = replace(node, discriminator=discriminator)
        alias: Any = info.validation_alias
        if isinstance(alias, (AliasChoices, AliasPath)):
            alias = alias.convert_to_aliases()
        default_kind, default_value = _default(info)
        field_metadata = (
            ('description', info.description),
            ('title', info.title),
            ('json_schema_extra', info.json_schema_extra),
        )
        try:
            json.dumps(field_metadata, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'{path}: metadata must be JSON serializable'
            ) from exc
        fields.append(
            FieldIR(
                name,
                target,
                info.alias,
                node.annotation,
                node.kind,
                info.is_required(),
                node.nullable,
                default_kind,
                default_value,
                node.constraints,
                node.values,
                info.serialization_alias,
                alias,
                discriminator,
                node,
                field_metadata,
            )
        )
    decorators = model.__pydantic_decorators__
    validators = []
    for group in (
        'validators',
        'field_validators',
        'root_validators',
        'model_validators',
        'field_serializers',
        'model_serializers',
        'computed_fields',
    ):
        for name, decorator in sorted(getattr(decorators, group).items()):
            validators.append(
                (f'{group}.{name}', _callable_hash(decorator.func))
            )

    # Core schema is consumed to record validation operations without process-
    # specific ref IDs.
    def core_types(value: Any) -> set[str]:
        if isinstance(value, dict):
            found = (
                {value['type']}
                if isinstance(value.get('type'), str)
                else set()
            )
            return found.union(
                *(core_types(v) for k, v in value.items() if k != 'metadata')
            )
        if isinstance(value, list | tuple):
            return set().union(*(core_types(v) for v in value))
        return set()

    config = {
        k: v
        for k, v in model.model_config.items()
        if isinstance(v, str | int | float | bool | type(None))
    }
    metadata = (
        ('source_sha256', _callable_hash(model)),
        (
            'core_schema_sha256',
            _core_fingerprint(model.__pydantic_core_schema__),
        ),
        (
            'core_schema_types',
            sorted(core_types(model.__pydantic_core_schema__)),
        ),
        ('config', config),
    )
    return ModelIR(
        model.__module__,
        model.__qualname__,
        target_name or model.__name__,
        tuple(fields),
        tuple(validators),
        metadata,
    )


def model_graph(models: Any) -> tuple[ModelIR, ...]:
    """Order schemas by dependency and keep named back edges."""
    found: dict[str, type[BaseModel]] = {}

    def visit_type(value: Any) -> None:
        if get_origin(value) is Annotated:
            visit_type(get_args(value)[0])
        elif _is_subclass(value, BaseModel):
            visit(value)
        else:
            for arg in get_args(value):
                visit_type(arg)

    def visit(model: type[BaseModel]) -> None:
        identity = f'{model.__module__}.{model.__qualname__}'
        if identity in found:
            if found[identity] is not model:
                raise ValueError(
                    f'{identity}: conflicting source model identities'
                )
            return
        found[identity] = model
        build_model_ir(model)
        for info in model.model_fields.values():
            visit_type(info.annotation)

    for model in models:
        visit(model)
    irs = {key: build_model_ir(value) for key, value in found.items()}
    ordered, active, done = [], set(), set()

    def refs(node: TypeIR | None) -> set[str]:
        if node is None:
            return set()
        return ({node.reference} if node.reference else set()).union(
            *(refs(c) for c in node.children)
        )

    def order(key: str) -> None:
        if key in done or key in active:
            return
        active.add(key)
        for ref in sorted(
            set().union(*(refs(f.type_ir) for f in irs[key].fields))
        ):
            if ref in irs:
                order(ref)
        active.remove(key)
        done.add(key)
        ordered.append(irs[key])

    for key in sorted(irs):
        order(key)
    return tuple(ordered)
