# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import Any, Literal

import msgspec

from marimo._config.config_schema import MarimoConfig


class ConfigurationSource(msgspec.Struct, rename="camel", kw_only=True):
    id: str
    kind: str
    label: str
    writable: bool


class ConfigurationProvenance(msgspec.Struct, rename="camel", kw_only=True):
    path: tuple[str, ...]
    source_id: str


class ConfigurationSnapshot(msgspec.Struct, rename="camel", kw_only=True):
    effective_config: MarimoConfig
    source_id: str
    source_config: dict[str, Any]
    sources: list[ConfigurationSource]
    provenance: list[ConfigurationProvenance]


class ConfigurationChange(
    msgspec.Struct, rename="camel", kw_only=True, forbid_unknown_fields=True
):
    path: tuple[str, ...]
    value: Any = msgspec.UNSET
    unset: Literal[True] | msgspec.UnsetType = msgspec.UNSET


class ReadConfigurationRequest(msgspec.Struct, rename="camel", kw_only=True):
    source_id: str = "user"


class UpdateConfigurationRequest(
    msgspec.Struct, rename="camel", kw_only=True, forbid_unknown_fields=True
):
    source_id: str
    changes: list[ConfigurationChange]


class ConfigurationIssue(msgspec.Struct, rename="camel", kw_only=True):
    path: tuple[str, ...]
    message: str


class ConfigurationError(msgspec.Struct, rename="camel", kw_only=True):
    code: Literal[
        "invalid_request",
        "unknown_source",
        "read_only_source",
        "permission_denied",
        "validation_error",
        "unsupported_value",
        "persistence_error",
    ]
    message: str
    issues: list[ConfigurationIssue] = msgspec.field(default_factory=list)


class ConfigurationErrorResponse(msgspec.Struct, rename="camel", kw_only=True):
    error: ConfigurationError
    success: Literal[False] = False


class ConfigurationResponse(msgspec.Struct, rename="camel", kw_only=True):
    configuration: ConfigurationSnapshot
    success: Literal[True] = True
    warnings: list[ConfigurationIssue] = msgspec.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = msgspec.to_builtins(self)
        result["configuration"]["effectiveConfig"] = (
            self.configuration.effective_config.to_dict()
        )
        return result
