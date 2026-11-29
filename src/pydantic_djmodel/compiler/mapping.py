"""Validated create/reconstruct adapters over checked-in Django classes.

No classes, migrations, schema or authorization policies are generated here.
Consumers must authorize before using these generic persistence helpers.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from types import ModuleType
from typing import Any, TypeVar, cast

from pydantic import AnyUrl, BaseModel

from .codec import decode, encode

ModelT = TypeVar('ModelT', bound=BaseModel)


class Mapper:
    """Bind explicit trusted source classes to an imported generated module.

    Creation is atomic, never updates an existing graph, and rolls back if a
    database conversion loses information. Schema upgrades and deletion
    of owned graphs require explicit consumer transactions/migrations.
    """

    def __init__(
        self,
        module: ModuleType,
        source_models: Sequence[type[BaseModel]],
        *,
        using: str = 'default',
    ):
        self.module = module
        self.using = using
        self.binding = module.DJMODEL_BINDING
        if self.binding.get('schema_version') != '1.0.0':
            raise ValueError('Unsupported binding version')
        self.registry = {
            f'{m.__module__}.{m.__qualname__}': m for m in source_models
        }
        if self.registry.keys() != self.binding['models'].keys():
            raise ValueError(
                'Provide exactly the source classes in the generated graph'
            )
        for identity, spec in self.binding['models'].items():
            import hashlib
            import json

            from .ir import build_model_ir

            schema = build_model_ir(self.registry[identity]).as_dict()
            fingerprint = hashlib.sha256(
                json.dumps(
                    schema,
                    sort_keys=True,
                    separators=(',', ':'),
                    allow_nan=False,
                ).encode()
            ).hexdigest()
            if (
                spec.get('schema_sha256') != fingerprint
                or spec['fields'].keys()
                != self.registry[identity].model_fields.keys()
            ):
                raise ValueError(
                    'Stale generated binding; regenerate before persistence'
                )
            if any(f['strategy'] == 'custom' for f in spec['fields'].values()):
                raise ValueError(
                    'Custom field expressions require a consumer-owned '
                    'persistence adapter'
                )

    @staticmethod
    def _scalar(value: Any) -> Any:
        if isinstance(value, Enum):
            return value.value
        if isinstance(value, AnyUrl):
            return str(value)
        return value

    def persist(self, value: ModelT) -> Any:
        """Persist and verify an owned graph before commit."""
        from django.db import transaction

        encoded = encode(
            value
        )  # Detect value cycles and unsupported codecs before writing.
        restored = decode(
            encoded, self.registry
        )  # Revalidate source/model-level invariants.
        with transaction.atomic(using=self.using):
            row = self._persist(restored)
            reconstructed = self.reconstruct(row, type(value))
            if encode(reconstructed) != encoded:
                raise ValueError(
                    'Persistence changed the validated value; transaction '
                    'rolled back'
                )
            return row

    def _persist(self, value: BaseModel) -> Any:
        identity = f'{type(value).__module__}.{type(value).__qualname__}'
        spec = self.binding['models'].get(identity)
        if spec is None:
            raise ValueError('Unregistered source model')
        state: dict[str, Any] = {
            'schema_version': '1.0.0',
            'model': identity,
            'set': sorted(value.model_fields_set),
            'scalar_values': {},
            'null_lists': [],
        }
        kwargs, collections = {}, []
        for name, field in spec['fields'].items():
            item = getattr(value, name)
            strategy, target = field['strategy'], field['target']
            if strategy == 'ordered':
                if item is None:
                    state['null_lists'].append(name)
                else:
                    collections.append((field, item))
            elif strategy == 'owned':
                kwargs[target] = None if item is None else self._persist(item)
            elif strategy == 'json':
                kwargs[target] = encode(item)
            elif strategy == 'scalar':
                kwargs[target] = self._scalar(item)
                # Preserve lexical Decimal/offset and omission independently of
                # SQL
                # normalization; reconstruct verifies these against persisted
                # columns.
                state['scalar_values'][name] = encode(item)
        row = getattr(self.module, spec['target'])(
            _djmodel_state=state, **kwargs
        )
        row._state.db = self.using
        row.full_clean()
        row.save(using=self.using, force_insert=True)
        for field, values in collections:
            child_type = getattr(self.module, field['child'])
            for ordinal, item in enumerate(values):
                stored = (
                    self._persist(item)
                    if field['item_kind'] == 'model' and item is not None
                    else self._scalar(item)
                )
                child = child_type(
                    parent=row,
                    ordinal=ordinal,
                    value=stored,
                    _djmodel_value=encode(item)
                    if field['item_kind'] != 'model'
                    else None,
                )
                child.full_clean()
                child.save(using=self.using, force_insert=True)
        return row

    def reconstruct(self, row: Any, model: type[ModelT]) -> ModelT:
        """Reconstruct a source model from a saved graph."""
        identity = f'{model.__module__}.{model.__qualname__}'
        spec = self.binding['models'].get(identity)
        if spec is None or type(row) is not getattr(
            self.module, spec['target']
        ):
            raise ValueError('Model/binding mismatch')
        if row.pk is None or row._state.db != self.using:
            raise ValueError(
                'Reconstruction requires a persisted row on the bound database'
            )
        return cast(
            ModelT,
            self._reconstruct(
                type(row).objects.using(self.using).get(pk=row.pk),
                identity,
                frozenset(),
            ),
        )

    def _reconstruct(
        self, row: Any, identity: str, active: frozenset[tuple[object, ...]]
    ) -> BaseModel:
        key = (type(row), row.pk)
        if key in active:
            raise ValueError('Cyclic persisted ownership graph')
        active = active | {key}
        spec = self.binding['models'][identity]
        state = row._djmodel_state
        if (
            state.get('schema_version') != '1.0.0'
            or state.get('model') != identity
        ):
            raise ValueError('Missing or incompatible persistence state')
        values: dict[str, Any] = {}
        for name, field in spec['fields'].items():
            strategy = field['strategy']
            if strategy == 'ordered':
                children = list(
                    getattr(row, field['related'])
                    .using(self.using)
                    .order_by('ordinal')
                )
                if [c.ordinal for c in children] != list(range(len(children))):
                    raise ValueError(
                        'Non-contiguous persisted collection order'
                    )
                if name in state['null_lists']:
                    if children:
                        raise ValueError('Null collection has persisted items')
                    values[name] = None
                else:
                    items = []
                    for child in children:
                        if field['item_kind'] == 'model':
                            item = (
                                None
                                if child.value is None
                                else self._reconstruct(
                                    child.value, field['reference'], active
                                )
                            )
                        else:
                            item = decode(child._djmodel_value, self.registry)
                            if self._scalar(item) != child.value:
                                raise ValueError(
                                    f'{identity}.{name}: ordered scalar '
                                    'preservation/projection mismatch'
                                )
                        items.append(item)
                    values[name] = items
            elif strategy == 'owned':
                value = getattr(row, field['target'])
                values[name] = (
                    None
                    if value is None
                    else self._reconstruct(value, field['reference'], active)
                )
            elif strategy == 'json':
                values[name] = decode(
                    getattr(row, field['target']), self.registry
                )
            else:
                preserved = decode(state['scalar_values'][name], self.registry)
                projected = getattr(row, field['target'])
                if self._scalar(preserved) != projected:
                    raise ValueError(
                        f'{identity}.{name}: scalar preservation/projection '
                        'mismatch'
                    )
                values[name] = preserved
        model = self.registry[identity]
        result = cast(
            BaseModel,
            getattr(model, 'model_validate')(
                values, by_alias=False, by_name=True
            ),
        )
        fields_set = set(state['set'])
        if not fields_set.issubset(model.model_fields):
            raise ValueError('Invalid preserved field presence')
        result.__pydantic_fields_set__ = fields_set
        # The source schema may coerce a tampered projection; don't hide that
        # change.
        for name, value in values.items():
            if encode(getattr(result, name)) != encode(value):
                # Scalar enums/URI are intentionally represented as base
                # values.
                if self._scalar(getattr(result, name)) != value:
                    raise ValueError(
                        f'{identity}.{name}: reconstruction changed '
                        'persisted data'
                    )
        return result
