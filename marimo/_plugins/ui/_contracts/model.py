# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from marimo._runtime.functions import Function

if TYPE_CHECKING:
    from types import UnionType

    from pydantic import GetJsonSchemaHandler
    from pydantic.json_schema import JsonSchemaValue
    from pydantic_core import CoreSchema

    from marimo._types.ids import CellId_t

Config = TypeVar("Config", bound=Mapping[str, object])
State = TypeVar("State", bound=Mapping[str, object])


@dataclass(frozen=True)
class Default:
    """Declare a client default without importing Pydantic at runtime."""

    value: object

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {**handler(schema), "default": self.value}


@dataclass(frozen=True)
class Description:
    """Describe a wire field for schema consumers and IDEs."""

    text: str

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {**handler(schema), "description": self.text}


@dataclass(frozen=True)
class RPC:
    args: type
    result: type
    summary: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class ModelContract(Generic[Config, State]):
    """Versioned wire types shared by all instances of a widget."""

    id: str
    config: type[Config]
    state: type[State]
    rpcs: Mapping[str, RPC] = field(default_factory=dict)
    messages: type | UnionType | None = None
    summary: str | None = None
    description: str | None = None

    def bind(
        self, instance: object, name: str, *, cell_id: CellId_t | None = None
    ) -> Function[Any, Any]:
        rpc = self.rpcs[name]
        return Function(
            name, rpc.args, getattr(instance, f"_{name}"), cell_id=cell_id
        )
