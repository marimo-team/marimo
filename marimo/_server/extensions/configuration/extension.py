# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import msgspec

from marimo._config.config import (
    DEFAULT_CONFIG,
    PartialMarimoConfig,
    parse_config,
)
from marimo._config.config_schema import MarimoConfig
from marimo._config.manager import (
    MarimoConfigManager,
    ProjectConfigReader,
    UserConfigStore,
)
from marimo._config.notebook_store import NotebookConfigStore
from marimo._config.provenance import ConfigPath
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import config_leaf_types
from marimo._config.secrets import (
    redact_secrets_partial,
    restore_secret_placeholders,
)
from marimo._config.store import ConfigStore
from marimo._core import protocol
from marimo._core.errors import Forbidden, NotFound
from marimo._core.result import Err, Ok
from marimo._runtime.commands import UpdateUserConfigCommand
from marimo._server.extensions.configuration import _generated as api
from marimo._utils.diagnostics import abbreviate_home

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from marimo._config.provenance import ConfigSource
    from marimo._server.extensions.scope import NotebookScope


def _get(values: dict[str, Any], path: ConfigPath) -> Any:
    current: Any = values
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return msgspec.UNSET
        current = current[key]
    return current


def _field(path: ConfigPath, value: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    section = result
    for key in path[:-1]:
        section = section.setdefault(key, {})
    section[path[-1]] = value
    return result


def _null(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_null(item) for item in value)
    return value is None


def _issue(path: ConfigPath, message: str) -> str:
    return f"{'.'.join(path)}: {message}"


class _Invalid(Exception):
    def __init__(self, issues: tuple[str, ...]) -> None:
        super().__init__(issues[0])
        self.issues = issues


class Configuration(api.Handlers):
    def __init__(
        self,
        manager: MarimoConfigManager,
        scope: NotebookScope[api.Configuration],
        *,
        writable: bool = True,
    ) -> None:
        self.manager = manager
        self._scope = scope
        self._writable = writable
        self._stores = manager.stores
        self.activate: Callable[[UpdateUserConfigCommand], None] | None = None
        scope.put(self._read())
        self._subscriptions = ExitStack()
        for store in self._stores.values():
            self._subscriptions.callback(
                store.subscribe(partial(self._store_changed, store))
            )

    def _source_label(self, store: ConfigStore) -> str:
        if self._writable:
            if isinstance(store, NotebookConfigStore):
                return (
                    abbreviate_home(store.filename)
                    if store.filename
                    else "Unsaved notebook"
                )
            if isinstance(store, (UserConfigStore, ProjectConfigReader)):
                path = store.source
                if isinstance(path, Path):
                    return abbreviate_home(str(path))
        return store.label

    def _read(self) -> api.Configuration:
        resolved = self.manager.get_config_with_sources(hide_secrets=False)
        effective = parse_config(resolved.config).to_dict()
        # Preserve editor defaults and legacy values formerly normalized in JS.
        effective["keymap"].setdefault("destructive_delete", True)
        if effective["completion"]["copilot"] is True:
            effective["completion"]["copilot"] = "github"
        redacted_effective = redact_secrets_partial(
            effective, mask_collections=True
        )
        source_ids: dict[ConfigSource, str] = {
            store.source: store.id
            for store in self._stores.values()
            if store.source != "default"
        }
        sources = {
            store.id: api.ConfigurationSource(
                id=store.id,
                label=self._source_label(store),
                writable=self._writable,
            )
            for store in self._stores.values()
        }
        origins = []
        defaults = DEFAULT_CONFIG.to_dict()
        for path in config_paths(effective):
            if _get(redacted_effective, path) is msgspec.UNSET:
                continue
            source = resolved.origins.get(path, "default")
            if _get(resolved.config, path) != _get(effective, path) and _get(
                effective, path
            ) == _get(defaults, path):
                source = "default"
            source_id = source_ids.get(source, str(source))
            sources.setdefault(
                source_id,
                api.ConfigurationSource(
                    id=source_id,
                    label={
                        "default": "Defaults",
                        "inferred": "Inferred defaults",
                        "env_var": "Environment variables",
                        "deprecated_env_var": "Legacy environment variables",
                        "cli": "Command line",
                        "override": "Overrides",
                    }.get(str(source), str(source)),
                    writable=False,
                ),
            )
            origins.append(
                api.ConfigurationOrigin(path=path, source_id=source_id)
            )
        source_values = {
            store.id: redact_secrets_partial(
                store.read_layer().config, mask_collections=True
            )
            for store in self._stores.values()
        }
        defaults["keymap"].setdefault("destructive_delete", True)
        source_values["default"] = redact_secrets_partial(
            defaults, mask_collections=True
        )
        return api.Configuration(
            effective_config=redacted_effective,
            source_values=source_values,
            provenance=tuple(origins),
            sources=tuple(sources.values()),
        )

    def snapshot(self) -> api.Configuration:
        record = self._scope.record
        assert record is not None
        return record

    def _store_changed(
        self,
        store: ConfigStore,
        request_id: str | None,
        paths: tuple[ConfigPath, ...],
    ) -> None:
        self.refresh(request_id, paths if store.live_updates else ())

    def refresh(
        self, request_id: str | None = None, paths: tuple[ConfigPath, ...] = ()
    ) -> None:
        record = self._read()
        self._scope.put(record, request_id=request_id)
        if paths and self.activate is not None and request_id is not None:
            self.activate(
                UpdateUserConfigCommand(
                    self.manager.get_config(hide_secrets=False).to_dict(),
                    edited_paths=paths,
                )
            )

    def close(self) -> None:
        self._subscriptions.close()

    async def set(self, call: api.Set.Call) -> api.Set.Result:
        return self._set(call.body, call.headers.idempotency_key)

    def _set(
        self, body: api.SetConfigurationRequest, request_id: str
    ) -> api.Set.Result:
        if not self._writable:
            raise Forbidden("Configuration is read-only")
        store = self._stores.get(body.source_id)
        if store is None:
            if any(
                source.id == body.source_id
                for source in self.snapshot().sources
            ):
                raise Forbidden("This configuration source is read-only")
            raise NotFound("Unknown configuration source")
        issues = []
        leaves = config_leaf_types(MarimoConfig)
        seen: set[ConfigPath] = set()
        for change in body.changes:
            message = None
            if change.path not in leaves:
                message = "Choose a declared configuration field; collections are replaced as whole values."
            elif change.path in seen:
                message = "A field can only be changed once per request."
            elif (change.value is msgspec.UNSET) == (
                change.unset is msgspec.UNSET
            ):
                message = "Provide either a value or unset: true."
            elif (
                change.unset is not msgspec.UNSET and change.unset is not True
            ):
                message = "unset must be true."
            seen.add(change.path)
            if message is not None:
                issues.append(_issue(path=change.path, message=message))
        if not issues and body.changes:

            def edit(values: PartialMarimoConfig) -> None:
                restored: dict[ConfigPath, Any] = {}
                validation_issues = []
                for change in body.changes:
                    if change.value is msgspec.UNSET:
                        continue
                    try:
                        restored_field = restore_secret_placeholders(
                            _field(change.path, change.value), values
                        )
                    except ValueError:
                        validation_issues.append(
                            _issue(
                                change.path,
                                "No secret exists in this source to preserve. Enter a value or unset the field.",
                            )
                        )
                        continue
                    value = _get(restored_field, change.path)
                    restored[change.path] = value
                    message = None
                    try:
                        MarimoConfig.from_dict(_field(change.path, value))
                    except (ValueError, TypeError) as error:
                        detail = str(error).split(" - at ", 1)[0]
                        message = (
                            detail.split(", got ", 1)[0]
                            if detail.startswith("Expected ")
                            else "Invalid value for this configuration field."
                        )
                    if not store.supports_null and _null(value):
                        message = "This source cannot store null. Use unset to remove a value."
                    if message is not None:
                        validation_issues.append(
                            _issue(path=change.path, message=message)
                        )
                if validation_issues:
                    raise _Invalid(tuple(validation_issues))
                for change in body.changes:
                    section = values
                    for key in change.path[:-1]:
                        if key not in section:
                            if change.unset is True:
                                break
                            section[key] = {}
                        if not isinstance(section[key], dict):
                            raise _Invalid(
                                (
                                    _issue(
                                        path=change.path,
                                        message="Repair the containing configuration section before editing this field.",
                                    ),
                                )
                            )
                        section = section[key]
                    else:
                        if change.unset is True:
                            section.pop(change.path[-1], None)
                        else:
                            section[change.path[-1]] = copy.deepcopy(
                                restored[change.path]
                            )

            try:
                store.edit(
                    edit,
                    request_id=request_id,
                    paths=tuple(change.path for change in body.changes),
                )
            except _Invalid as error:
                issues.extend(error.issues)
            except (OSError, ValueError, TypeError):
                return Err(
                    protocol.InternalProblem(
                        detail="Could not save configuration. Check the file format and permissions."
                    )
                )
        if issues:
            return Err(
                protocol.InvalidRequestProblem(detail="\n".join(issues))
            )
        return Ok(self.snapshot())


@contextmanager
def open(  # noqa: A001
    scope: NotebookScope[api.Configuration],
    manager: MarimoConfigManager,
    *,
    writable: bool = True,
) -> Iterator[Configuration]:
    state = Configuration(manager, scope, writable=writable)

    @contextmanager
    def bind_runtime(_runtime_id: protocol.RuntimeId) -> Iterator[None]:
        state.activate = scope.runtime.send
        try:
            yield
        finally:
            state.activate = None

    try:
        with scope.runtime.while_ready(bind_runtime):
            yield state
    finally:
        state.close()
