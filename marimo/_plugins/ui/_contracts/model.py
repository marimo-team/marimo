# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from pydantic import GetJsonSchemaHandler
    from pydantic.json_schema import JsonSchemaValue
    from pydantic_core import CoreSchema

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
class ModelContract(Generic[Config, State]):
    """Versioned wire types shared by all instances of a widget."""

    id: str
    config: type[Config]
    state: type[State]
