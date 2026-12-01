# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import msgspec

from marimo._config.config import (
    DEFAULT_CONFIG,
    PartialMarimoConfig,
    parse_config,
)
from marimo._config.config_schema import MarimoConfig
from marimo._config.manager import MarimoConfigManager, UserConfigStore
from marimo._config.models import (
    ConfigurationError,
    ConfigurationErrorResponse,
    ConfigurationIssue,
    ConfigurationProvenance,
    ConfigurationResponse,
    ConfigurationSnapshot,
    ConfigurationSource,
    ReadConfigurationRequest,
    UpdateConfigurationRequest,
)
from marimo._config.provenance import (
    ConfigLayer,
    ConfigurationSourceId,
)
from marimo._config.resolver import (
    config_paths,
    merge_resolved_configs,
    resolve_config_with_sources,
)
from marimo._config.schema_utils import config_leaf_types
from marimo._config.secrets import SECRET_PLACEHOLDER, redact_secrets_partial

if TYPE_CHECKING:
    from collections.abc import Callable


class ConfigurationException(Exception):
    def __init__(self, error: ConfigurationError) -> None:
        super().__init__(error.message)
        self.error = error


class MemoryUserConfigStore(UserConfigStore):
    def __init__(self, config: PartialMarimoConfig) -> None:
        self.config = copy.deepcopy(config)

    @property
    def source(self) -> ConfigurationSourceId:
        return ConfigurationSourceId("user")

    def read(self) -> PartialMarimoConfig:
        return copy.deepcopy(self.config)

    def edit_config(self, edit: Callable[[PartialMarimoConfig], None]) -> None:
        candidate = self.read()
        edit(candidate)
        self.config = candidate


def _value_at(config: dict[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = config
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return msgspec.UNSET
        value = value[key]
    return value


def _field_config(path: tuple[str, ...], value: Any) -> PartialMarimoConfig:
    partial: dict[str, Any] = {}
    section = partial
    for key in path[:-1]:
        section = section.setdefault(key, {})
    section[path[-1]] = value
    return partial


def _contains_null(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    return value is None


def _retain_secrets(value: Any, previous: Any, redacted: Any) -> Any:
    if value == SECRET_PLACEHOLDER and redacted == SECRET_PLACEHOLDER:
        return previous
    if isinstance(value, dict):
        return {
            key: _retain_secrets(
                item,
                previous.get(key, msgspec.UNSET)
                if isinstance(previous, dict)
                else msgspec.UNSET,
                redacted.get(key, msgspec.UNSET)
                if isinstance(redacted, dict)
                else msgspec.UNSET,
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _retain_secrets(
                item,
                previous[index]
                if isinstance(previous, list) and index < len(previous)
                else msgspec.UNSET,
                redacted[index]
                if isinstance(redacted, list) and index < len(redacted)
                else msgspec.UNSET,
            )
            for index, item in enumerate(value)
        ]
    return value


class ConfigurationService:
    def __init__(
        self, manager: MarimoConfigManager, *, writable: bool = True
    ) -> None:
        self.manager = manager
        self.writable = writable

    def read(self, source_id: str = "user") -> ConfigurationSnapshot:
        base, overrides = self.manager.read_config_layers()
        sources: list[ConfigurationSource] = []
        values: dict[str, PartialMarimoConfig] = {}

        def identify(
            layer: ConfigLayer, identifier: str, kind: str, label: str
        ) -> ConfigLayer:
            sources.append(
                ConfigurationSource(
                    id=identifier,
                    kind=kind,
                    label=label,
                    writable=identifier == "user" and self.writable,
                )
            )
            values[identifier] = layer.config
            return ConfigLayer(layer.config, ConfigurationSourceId(identifier))

        base_layers = []
        for index, layer in enumerate(base):
            if index == len(base) - 1:
                label = (
                    "User (memory)"
                    if isinstance(
                        self.manager.user_config_mgr, MemoryUserConfigStore
                    )
                    else str(layer.source)
                )
                base_layers.append(identify(layer, "user", "user", label))
            elif layer.source == "default":
                base_layers.append(
                    identify(layer, "default", "default", "Defaults")
                )
            elif layer.config:
                base_layers.append(
                    identify(
                        layer,
                        f"inferred-{index}",
                        "inferred",
                        "Inferred defaults",
                    )
                )

        override_layers = []
        for index, layer in enumerate(overrides):
            source = layer.source
            if source == "default" and not layer.config:
                continue
            if isinstance(source, Path):
                kind = (
                    "project"
                    if source.name == "pyproject.toml"
                    else "notebook"
                )
            else:
                kind = str(source)
            label = {
                "env_var": "Environment variables",
                "deprecated_env_var": "Legacy environment variables",
                "cli": "Command line",
                "override": "Runtime overrides",
                "MARIMO_RESTRICT_SHARING": "Administrator restrictions",
            }.get(str(source), str(source))
            override_layers.append(
                identify(layer, f"source-{index}", kind, label)
            )
        resolved = merge_resolved_configs(
            resolve_config_with_sources(base_layers),
            resolve_config_with_sources(override_layers),
        )
        effective = parse_config(resolved.config)
        effective_values = effective.to_dict()
        defaults = DEFAULT_CONFIG.to_dict()
        provenance = []
        for path in config_paths(effective_values):
            origin = resolved.origins.get(path, "default")
            raw = _value_at(resolved.config, path)
            # Recovery defaults must not be attributed to a malformed source value.
            recovered = False
            if raw is not msgspec.UNSET and raw != _value_at(
                effective_values, path
            ):
                try:
                    MarimoConfig.from_dict(_field_config(path, raw))
                except (msgspec.ValidationError, TypeError, ValueError):
                    recovered = True
            if recovered:
                if _value_at(effective_values, path) == _value_at(
                    defaults, path
                ):
                    origin = "default"
                else:
                    if "recovery" not in values:
                        identify(
                            ConfigLayer({}, "inferred"),
                            "recovery",
                            "inferred",
                            "Recovered configuration",
                        )
                    section = values["recovery"]
                    for key in path[:-1]:
                        section = section.setdefault(key, {})
                    section[path[-1]] = _value_at(effective_values, path)
                    origin = ConfigurationSourceId("recovery")
            provenance.append(
                ConfigurationProvenance(path=path, source_id=str(origin))
            )
        if source_id not in values:
            raise ConfigurationException(
                ConfigurationError(
                    code="unknown_source",
                    message="Unknown configuration source.",
                )
            )
        return ConfigurationSnapshot(
            effective_config=MarimoConfig.from_dict(
                redact_secrets_partial(effective_values)
            ),
            source_id=source_id,
            source_config=redact_secrets_partial(values[source_id]),
            sources=sources,
            provenance=provenance,
        )

    def update(
        self, request: UpdateConfigurationRequest
    ) -> ConfigurationSnapshot:
        snapshot = self.read(request.source_id)
        source = next(
            source
            for source in snapshot.sources
            if source.id == request.source_id
        )
        if not source.writable:
            raise ConfigurationException(
                ConfigurationError(
                    code="read_only_source",
                    message="This configuration source is read-only.",
                )
            )
        leaves = config_leaf_types(MarimoConfig)
        issues = []
        seen: set[tuple[str, ...]] = set()
        for change in request.changes:
            path = change.path
            message = None
            if path not in leaves:
                message = "Choose a declared configuration field; collections are edited as whole values."
            elif path in seen:
                message = "A configuration field can only be changed once per request."
            elif (change.value is msgspec.UNSET) == (
                change.unset is msgspec.UNSET
            ):
                message = "Provide either a value or unset: true."
            elif change.value is not msgspec.UNSET:
                try:
                    MarimoConfig.from_dict(_field_config(path, change.value))
                except (
                    msgspec.ValidationError,
                    TypeError,
                    ValueError,
                ) as error:
                    message = "Invalid value for this configuration field."
                    detail = str(error).split(" - at ", 1)[0]
                    if detail.startswith("Expected "):
                        message = detail.split(", got ", 1)[0] + "."
                if not isinstance(
                    self.manager.user_config_mgr, MemoryUserConfigStore
                ) and _contains_null(change.value):
                    raise ConfigurationException(
                        ConfigurationError(
                            code="unsupported_value",
                            message="TOML cannot store null values. Use unset to remove a field.",
                            issues=[
                                ConfigurationIssue(
                                    path=path,
                                    message="This source cannot store null values.",
                                )
                            ],
                        )
                    )
            seen.add(path)
            if message:
                issues.append(ConfigurationIssue(path=path, message=message))
        if issues:
            raise ConfigurationException(
                ConfigurationError(
                    code="validation_error",
                    message="Configuration was not changed.",
                    issues=issues,
                )
            )

        if not request.changes:
            return snapshot

        def edit(config: PartialMarimoConfig) -> None:
            redacted = redact_secrets_partial(config)
            for change in request.changes:
                section = config
                for key in change.path[:-1]:
                    if key not in section:
                        if change.unset is True:
                            break
                        section[key] = {}
                    if not isinstance(section[key], dict):
                        raise ConfigurationException(
                            ConfigurationError(
                                code="validation_error",
                                message="Repair the containing configuration section before editing this field.",
                                issues=[
                                    ConfigurationIssue(
                                        path=change.path,
                                        message="The containing section is not a configuration object.",
                                    )
                                ],
                            )
                        )
                    section = section[key]
                else:
                    if change.unset is True:
                        section.pop(change.path[-1], None)
                    else:
                        section[change.path[-1]] = copy.deepcopy(
                            _retain_secrets(
                                change.value,
                                _value_at(config, change.path),
                                _value_at(redacted, change.path),
                            )
                        )

        try:
            self.manager.user_config_mgr.edit_config(edit)
        except ConfigurationException:
            raise
        except (OSError, ValueError, TypeError):
            raise ConfigurationException(
                ConfigurationError(
                    code="persistence_error",
                    message="Could not write the configuration source. Check its format and file permissions.",
                )
            ) from None
        return self.read(request.source_id)


def configuration_result(
    operation: Callable[[], ConfigurationSnapshot],
) -> ConfigurationResponse | ConfigurationErrorResponse:
    try:
        return ConfigurationResponse(configuration=operation())
    except ConfigurationException as error:
        return ConfigurationErrorResponse(error=error.error)


T = TypeVar("T", bound=msgspec.Struct)


def _decode_request(request: bytes | str, cls: type[T]) -> T:
    try:
        return msgspec.json.decode(request, type=cls)
    except (msgspec.DecodeError, msgspec.ValidationError):
        raise ConfigurationException(
            ConfigurationError(
                code="invalid_request",
                message="Invalid configuration request.",
            )
        ) from None


def decode_configuration_update(
    request: bytes | str,
) -> UpdateConfigurationRequest:
    return _decode_request(request, UpdateConfigurationRequest)


def decode_configuration_read(
    request: bytes | str,
) -> ReadConfigurationRequest:
    return _decode_request(request, ReadConfigurationRequest)
