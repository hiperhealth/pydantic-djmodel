"""Test package discovery and relationship inference for Pydantic schemas."""

from pathlib import Path

import pytest

from django.db import models
from django.test.utils import isolate_apps
from pydantic_djmodel.registry import ModelRegistry


def test_discover_and_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discover related schemas and skip excluded classes and subpackages."""
    package = tmp_path / 'registry_example'
    package.mkdir()
    (package / '__init__.py').write_text(
        'from __future__ import annotations\n'
        'from pydantic import BaseModel\n'
        'class Owner(BaseModel):\n'
        '    id: str\n'
        '    group: Group | None = None\n',
        encoding='utf-8',
    )
    (package / 'groups.py').write_text(
        'from __future__ import annotations\n'
        'from pydantic import BaseModel\n'
        'class Attachment(BaseModel):\n'
        '    location: str\n'
        'class Note(BaseModel):\n'
        '    text: str\n'
        'class Group(BaseModel):\n'
        '    owner: Owner | None\n'
        '    members: list[Owner]\n'
        '    attachment: Attachment | None = None\n'
        '    note: Note | None = None\n',
        encoding='utf-8',
    )
    excluded = package / 'excluded'
    excluded.mkdir()
    (excluded / '__init__.py').write_text(
        'raise AssertionError("Discovery imported an excluded package")\n',
        encoding='utf-8',
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    registry = ModelRegistry().discover(
        'registry_example',
        exclude=[
            'registry_example.excluded',
            'registry_example.groups.Attachment',
            'Note',
        ],
    )
    assert set(registry.schemas) == {
        'registry_example.Owner',
        'registry_example.groups.Group',
    }

    with isolate_apps('tests') as isolated:
        generated = registry.build('tests.models')
        assert generated['Group'] is isolated.get_model('tests', 'Group')
        group_fields = generated['Group']._meta
        owner_fields = generated['Owner']._meta
        assert isinstance(
            owner_fields.get_field('pydantic_id'), models.CharField
        )
        assert (
            owner_fields.get_field('group').related_model is generated['Group']
        )
        owner = group_fields.get_field('owner')
        assert isinstance(owner, models.ForeignKey)
        assert owner.related_model is generated['Owner']
        assert owner.null
        members = group_fields.get_field('members')
        assert isinstance(members, models.ManyToManyField)
        assert members.related_model is generated['Owner']
        assert isinstance(
            group_fields.get_field('attachment'), models.JSONField
        )
        assert isinstance(group_fields.get_field('note'), models.JSONField)
