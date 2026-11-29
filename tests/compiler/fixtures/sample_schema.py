"""Domain-neutral synthetic compiler and persistence fixtures."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AliasChoices,
    AliasPath,
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)
from pydantic_djmodel.compiler import ExternalReference


class Level(IntEnum):
    """An integer enumeration with two members."""

    LOW = 1
    HIGH = 2


class Color(StrEnum):
    """A string enumeration with two members."""

    RED = 'red'
    BLUE = 'blue'


class Component(BaseModel):
    """A component with text and decimal constraints."""

    label: str = Field(min_length=1, max_length=40, pattern='^[a-zA-Z]+$')
    price: Decimal = Field(max_digits=10, decimal_places=2, ge=Decimal('0'))


class Node(BaseModel):
    """A recursively nested schema."""

    label: str
    next: Node | None = None
    children: list[Node] = Field(default_factory=list)


class TextChoice(BaseModel):
    """The text branch of a tagged union."""

    kind: Literal['text']
    value: str


class NumberChoice(BaseModel):
    """The numeric branch of a tagged union."""

    kind: Literal['number']
    value: int


class Sample(BaseModel):
    """Exercise the field types stored by the compiler."""

    model_config = ConfigDict(ser_json_bytes='base64', val_json_bytes='base64')
    externalId: UUID = Field(
        alias='external-id', serialization_alias='externalID'
    )
    title: str = Field(
        validation_alias=AliasChoices('title', AliasPath('label', 'text'))
    )
    born: date
    at: datetime
    clock: time
    duration: timedelta
    blob: bytes
    link: AnyUrl
    level: Level
    color: Color
    enabled: Literal[True]
    component: Component
    items: list[Component]
    counts: list[Annotated[int, Field(ge=0)]]
    links: list[AnyUrl]
    optionalComponents: list[Component | None]
    amounts: list[Annotated[Decimal, Field(max_digits=8, decimal_places=2)]]
    nullableItems: list[str] | None = None
    omitted: str | None = None
    explicitNull: str | None = None
    tree: Node
    choice: Annotated[TextChoice | NumberChoice, Field(discriminator='kind')]
    scalarChoice: str | int
    dimensions: tuple[int, str]
    labels: set[str]
    flags: frozenset[int]
    prices: dict[str, Decimal]
    external: Annotated[str, ExternalReference('example:v1')]

    @model_validator(mode='after')
    def valid_counts(self) -> Sample:
        """Exercise valid counts."""
        if sum(self.counts) > 1000:
            raise ValueError('Synthetic counts exceed limit')
        return self
