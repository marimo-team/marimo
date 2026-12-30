# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    TypeVar,
    overload,
)

from marimo._messaging.mimetypes import KnownMimeType
from marimo._messaging.notification import (
    QueryParamsAppendNotification,
    QueryParamsClearNotification,
    QueryParamsDeleteNotification,
    QueryParamsSetNotification,
)
from marimo._messaging.notification_utils import broadcast_notification
from marimo._messaging.types import Stream
from marimo._output.rich_help import mddoc
from marimo._runtime.commands import (
    ListOrValue,
    Primitive,
    SerializedCLIArgs,
    SerializedQueryParams,
)
from marimo._runtime.state import State, StateRegistry

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


@mddoc
class QueryParams(State[SerializedQueryParams]):
    """Query parameters for a marimo app."""

    IGNORED_KEYS = {
        "access_token",
        "refresh_token",
        "session_id",
    }

    def __init__(
        self,
        params: dict[str, str | list[str]],
        stream: Stream | None = None,
        _registry: StateRegistry | None = None,
    ):
        super().__init__(params, _registry=_registry)
        self._params = params
        self._stream = stream

    def _replace_all(self, params: SerializedQueryParams) -> bool:
        """Apply browser history without pushing a new history entry."""
        filtered: SerializedQueryParams = {}
        for key, value in params.items():
            if key in self.IGNORED_KEYS:
                continue
            if isinstance(value, str):
                filtered[key] = value
            elif value:
                filtered[key] = value[0] if len(value) == 1 else list(value)

        if filtered == self._params:
            return False

        self._params.clear()
        self._params.update(filtered)
        self._value = self._params
        return True

    T = TypeVar("T", str, list[str])

    @overload
    def get(self, key: str) -> str | list[str] | None: ...

    @overload
    def get(self, key: str, default: T) -> str | list[str] | T: ...

    def get(
        self, key: str, default: str | list[str] | None = None
    ) -> str | list[str] | None:
        """Get the value of the query parameter.

        Args:
            key: The key to look up
            default: Value to return if key is not found

        Returns:
            A str if there is only one item, a list of str otherwise.
            If key is not found and default is provided, returns default.
        """
        if key not in self._params:
            return default
        return self._params[key]

    def get_all(self, key: str) -> list[str]:
        """Get the value of a query parameter as a list."""
        value = self._params.get(key)
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [value]

    def __getitem__(self, key: str) -> str | list[str] | None:
        return self.get(key)

    def __contains__(self, key: str) -> bool:
        return key in self._params

    def __len__(self) -> int:
        return len(self._params)

    def __iter__(self) -> Iterator[str]:
        return iter(self._params)

    def __repr__(self) -> str:
        return f"QueryParams({self._params})"

    def __str__(self) -> str:
        return str(self._params)

    def __setitem__(self, key: str, value: str | list[str]) -> None:
        if value is None or value == []:  # type: ignore
            self.remove(key)
            return
        # We always overwrite the value
        self._params[key] = value
        broadcast_notification(
            QueryParamsSetNotification(key, value), self._stream
        )
        self._set_value(self._params)

    def __delitem__(self, key: str) -> None:
        del self._params[key]
        broadcast_notification(
            QueryParamsDeleteNotification(key, None), self._stream
        )
        self._set_value(self._params)

    def set(self, key: str, value: str | list[str]) -> None:
        """Set the value of a query parameter."""
        self[key] = value

    def append(self, key: str, value: str) -> None:
        """Append a value to a list of values

        Args:
            key: The key identifying the list; the list will be created if needed.
            value: The value to append.
        """
        if key not in self._params:
            self._params[key] = value
            broadcast_notification(
                QueryParamsAppendNotification(key, value), self._stream
            )
            self._set_value(self._params)
            return

        current_value = self._params[key]
        if isinstance(current_value, list):
            current_value.append(value)
        else:
            self._params[key] = [current_value, value]

        broadcast_notification(
            QueryParamsAppendNotification(key, value), self._stream
        )
        self._set_value(self._params)

    def remove(self, key: str, value: str | None = None) -> None:
        """Remove a value from a list of values.

        Args:
            key: The key identifying the list; no-op if absent.
            value: The optional value to remove; if not given the entire list gets removed.
        """
        if key not in self._params:
            return
        # If value is None, remove the key
        if value is None:
            del self._params[key]
            broadcast_notification(
                QueryParamsDeleteNotification(key, value), self._stream
            )
            self._set_value(self._params)
            return

        current_value = self._params[key]
        if isinstance(current_value, list):
            current_value.remove(value)
        elif current_value == value:
            del self._params[key]

        broadcast_notification(
            QueryParamsDeleteNotification(key, value), self._stream
        )
        self._set_value(self._params)

    def _mime_(self) -> tuple[KnownMimeType, str]:
        from marimo._plugins.stateless.tree import tree

        return tree(self._params)._mime_()

    def clear(self) -> None:
        """Clear all query params."""
        self._params.clear()
        broadcast_notification(QueryParamsClearNotification(), self._stream)
        self._set_value(self._params)

    def to_dict(self) -> dict[str, str | list[str]]:
        return self._params


@mddoc
class CLIArgs:
    """CLI args passed to a marimo app."""

    def __init__(
        self,
        params: SerializedCLIArgs,
    ):
        self._params = params

    T = TypeVar("T", Primitive, list[Primitive])

    @overload
    def get(self, key: str) -> ListOrValue[Primitive] | None: ...

    @overload
    def get(self, key: str, default: T) -> ListOrValue[Primitive] | T: ...

    def get(
        self, key: str, default: ListOrValue[Primitive] | None = None
    ) -> ListOrValue[Primitive] | None:
        """Get the value of the CLI arg.

        Args:
            key: The key to look up
            default: Value to return if key is not found

        Returns:
            A singleton value if there is only one item,
            a list of values otherwise.
            If key is not found and default is provided, returns default.
        """
        if key not in self._params:
            return default
        return self._params[key]

    def get_all(self, key: str) -> list[Primitive]:
        """Get the value of a CLI arg as a list."""
        value = self._params.get(key)
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [value]

    def __getitem__(self, key: str) -> ListOrValue[Primitive] | None:
        return self.get(key)

    def __contains__(self, key: str) -> bool:
        return key in self._params

    def __len__(self) -> int:
        return len(self._params)

    def __iter__(self) -> Iterator[ListOrValue[Primitive]]:
        return iter(self._params)

    def __repr__(self) -> str:
        return f"CLIArgs({self._params})"

    def __str__(self) -> str:
        return str(self._params)

    def _mime_(self) -> tuple[KnownMimeType, str]:
        from marimo._plugins.stateless.tree import tree

        return tree(self._params)._mime_()

    def to_dict(self) -> SerializedCLIArgs:
        return self._params

    def items(self) -> Iterable[tuple[str, ListOrValue[Primitive]]]:
        return self._params.items()

    def keys(self) -> Iterable[str]:
        return self._params.keys()
