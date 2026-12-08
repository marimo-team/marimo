# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import dataclasses
import datetime
import json
import types
from enum import Enum
from typing import (
    Any,
    Literal,
    NotRequired,
    Optional,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

import msgspec
import msgspec.json

T = TypeVar("T")

_UNION_ORIGINS = (Union, types.UnionType)


def to_snake(string: str) -> str:
    # basic conversion of javascript camel case to snake
    # does not handle contiguous caps
    return "".join(
        ["_" + i.lower() if i.isupper() else i for i in string]
    ).lstrip("_")


class _DataclassParser:
    def __init__(self, allow_unknown_keys: bool = False):
        self.allow_unknown_keys = allow_unknown_keys

    def _build_value(self, value: Any, cls: type[object]) -> object:
        # Handle basic types
        if cls is float and isinstance(value, (int, float)):
            return float(value)
        if cls is int and isinstance(value, int):
            return int(value)
        if cls is str and isinstance(value, str):
            return str(value)
        if cls is bool and isinstance(value, bool):
            return bool(value)
        if cls is bytes and isinstance(value, bytes):
            return bytes(value)

        # Handle date and datetime types
        if cls is datetime.date and isinstance(value, str):
            return datetime.datetime.fromisoformat(value).date()
        if cls is datetime.datetime and isinstance(value, str):
            return datetime.datetime.fromisoformat(value)

        if cls is Any:  # type: ignore[comparison-overlap]
            return value

        # Already a dataclass
        if dataclasses.is_dataclass(value):
            return value

        # Handle container types
        # origin_cls is not None if cls is a container (such as list,
        # tuple, set, ...)
        origin_cls = get_origin(cls)

        # Handle NewType - check if cls has __supertype__ attribute
        if hasattr(cls, "__supertype__"):
            # NewType returns its argument at runtime, but we need to validate
            # against the supertype
            supertype = cls.__supertype__
            return cls(self._build_value(value, supertype))  # type: ignore[call-arg]

        # Handle NotRequired type
        if origin_cls is NotRequired:
            (arg_type,) = get_args(cls)
            if value is None:
                return None
            return self._build_value(value, arg_type)

        if origin_cls is Optional:
            (arg_type,) = get_args(cls)
            if value is None:
                return None
            return self._build_value(value, arg_type)
        elif (origin_cls is list or origin_cls is set) and isinstance(
            value, (tuple, list, set)
        ):
            (arg_type,) = get_args(cls)
            return origin_cls(self._build_value(v, arg_type) for v in value)
        elif origin_cls is tuple and isinstance(value, (tuple, list)):
            arg_types = get_args(cls)
            if len(arg_types) == 2 and isinstance(
                arg_types[1], type(Ellipsis)
            ):
                return tuple(self._build_value(v, arg_types[0]) for v in value)
            return tuple(
                self._build_value(v, t)
                for v, t in zip(value, arg_types, strict=False)
            )
        elif origin_cls is dict and isinstance(value, dict):
            key_type, value_type = get_args(cls)
            return {
                self._build_value(k, key_type): self._build_value(
                    v, value_type
                )
                for k, v in value.items()
            }
        elif origin_cls in _UNION_ORIGINS:
            arg_types = get_args(cls)
            for arg_type in arg_types:
                try:
                    return self._build_value(value, arg_type)
                # catch expected exceptions when conversion fails
                except (TypeError, ValueError):
                    continue
            raise ValueError(
                f"Value '{value}' does not fit any type of the union"
            )
        elif origin_cls is Literal:
            # if its a single Literal of an enum, we can just return the enum
            arg_types = get_args(cls)
            first_arg_type = arg_types[0]
            if (
                len(arg_types) == 1
                and isinstance(first_arg_type, Enum)
                and first_arg_type.value == value
            ):
                return first_arg_type
            if value not in arg_types:
                raise ValueError(
                    f"Value '{value}' does not fit any type of the literal"
                )
            return value
        elif isinstance(cls, type) and issubclass(cls, Enum):
            return cls(value)
        elif dataclasses.is_dataclass(cls):
            return self.build_dataclass(value, cls)

        if isinstance(cls, type) and issubclass(cls, msgspec.Struct):
            return _parse_msgspec(
                value, strict=not self.allow_unknown_keys, cls=cls
            )

        try:
            if isinstance(value, cls):
                return value
        except TypeError:
            pass

        raise ValueError(f"Value '{value}' does not fit '{cls}'")

    def build_dataclass(self, values: object, cls: type[T]) -> T:
        """Returns instance of dataclass [cls] instantiated from [values]."""

        if not isinstance(values, dict):
            raise ValueError(
                "value passed to build_dataclass needs to be a dictionary"
            )

        types = get_type_hints(cls)

        snake_cased_values = {
            to_snake(k): v for k, v in values.items() if not k.startswith("_")
        }
        if (
            not self.allow_unknown_keys
            and not snake_cased_values.keys() <= types.keys()
        ):
            unknown_keys = snake_cased_values.keys() - types.keys()
            raise ValueError(
                f"values in build_dataclass do not match arguments "
                f"for constructor. Unknown keys: {unknown_keys}. "
                f"Expected keys: {types.keys()}"
            )

        transformed = {
            k: self._build_value(v, types[k])
            for k, v in snake_cased_values.items()
            if k in types
        }

        return cls(**transformed)


def _parse_msgspec(
    value: bytes | str | dict[Any, Any], *, strict: bool, cls: type[T]
) -> T:
    # If it is a dict, it is already parsed and we can just build the dataclass.
    if isinstance(value, dict):
        return msgspec.convert(value, strict=strict, type=cls)

    return msgspec.json.decode(value, strict=strict, type=cls)


def parse_raw(
    message: bytes | str | dict[Any, Any],
    cls: type[T],
    allow_unknown_keys: bool = False,
) -> T:
    """Utility to parse a message as JSON, and instantiate into supplied type.

    Args:
        message: The message to parse
        cls: The type to instantiate. Must be a dataclass.
        allow_unknown_keys: Whether to allow unknown keys in the message.

    Returns:
        An instance of the supplied dataclass type.

    Notes:
        Supported collection types in the dataclass:
        - List, Tuple, Set, Dict
        - for Python 3.8 compatibility, must use collection types from
          the typing module (e.g., `typing.List[int]` instead of `list[int]`)

        Transforms all fields in the parsed JSON from camel case to snake case.
    """
    # Previous behavior (before using msgspec). Our DataClassParser handles
    # non-discrimated unions, unlike msgspec, so we use dataclasses for non-discrimated
    # union types. We could move off if we changed the over-the-wire types to have
    # a tag, but that would require updating the front end.
    if dataclasses.is_dataclass(cls):
        as_dict = (
            json.loads(message) if not isinstance(message, dict) else message
        )
        parser = _DataclassParser(allow_unknown_keys)
        return parser.build_dataclass(as_dict, cls)

    return _parse_msgspec(message, strict=not allow_unknown_keys, cls=cls)
