# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Annotated, Any, get_args, get_origin

from msgspec import Meta
from msgspec.structs import fields

from marimo._config.config_schema import MarimoConfig
from marimo._config.deprecations import CONFIG_ALIASES, legacy_app_settings
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import Config
from marimo._environments import script_metadata

if TYPE_CHECKING:
    from marimo._config.provenance import ConfigPath


def creation_config(config: MarimoConfig) -> dict[str, Any]:
    def collect(value: Config) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for item in fields(value):
            current = getattr(value, item.name)
            if isinstance(current, Config):
                if nested := collect(current):
                    result[item.encode_name] = nested
            elif get_origin(item.type) is Annotated and any(
                isinstance(extra, Meta)
                and (extra.extra or {}).get("persist_on_notebook_creation")
                for extra in get_args(item.type)[1:]
            ):
                result[item.encode_name] = current
        return result

    return collect(config)


def update_config_header(
    header: str,
    patch: dict[str, Any],
    *,
    markdown: bool = False,
    unset: tuple[ConfigPath, ...] = (),
) -> str:
    import tomlkit

    if markdown:
        from marimo._utils import yaml
        from marimo._utils.inline_script_metadata import (
            get_headers_from_frontmatter,
        )

        frontmatter = yaml.load(header) if header else {}
        if not isinstance(frontmatter, dict):
            frontmatter = {"header": header}
        headers = get_headers_from_frontmatter(frontmatter)
        current = headers["pyproject"] or headers["header"]
        updated = update_config_header(current, patch, unset=unset)
        if updated:
            if headers["pyproject"] or not headers["header"]:
                frontmatter["pyproject"] = script_metadata._manifest_text(
                    updated
                )[1]
            else:
                frontmatter["header"] = updated
        for name in legacy_app_settings((*config_paths(patch), *unset)):
            frontmatter.pop(name, None)
        return yaml.dump(frontmatter, sort_keys=False)

    match, text = script_metadata._manifest_text(header)
    if match is None and not patch:
        return header
    document = tomlkit.parse(text)
    tool = (
        document.setdefault("tool", {}) if patch else document.get("tool", {})
    )
    marimo = tool.setdefault("marimo", {}) if patch else tool.get("marimo", {})
    for path in unset:
        target: Any = marimo
        parents = []
        for key in path[:-1]:
            parents.append((target, key))
            target = target.get(key, {})
            if not isinstance(target, MutableMapping):
                break
        else:
            target.pop(path[-1], None)
            if len(path) == 2:
                for old, new in CONFIG_ALIASES.get(path[0], {}).items():
                    if new == path[1]:
                        target.pop(old, None)
            for parent, key in reversed(parents):
                if parent.get(key) == {}:
                    parent.pop(key, None)
    if not patch and not marimo:
        tool.pop("marimo", None)
        if not tool:
            document.pop("tool", None)
    for section, values in patch.items():
        table = marimo.setdefault(section, {})
        for key, value in values.items():
            table[key] = value
    block = script_metadata.wrap_block(tomlkit.dumps(document))
    if match is not None:
        return script_metadata.replace_block(header, block)
    return block + "\n" + header


def read_notebook_config(
    header: str, *, markdown: bool = False, location: str | None = None
) -> dict[str, Any]:
    from marimo._config.reader import sanitize_script_metadata_config

    if markdown:
        from marimo._utils import yaml
        from marimo._utils.inline_script_metadata import (
            get_headers_from_frontmatter,
        )

        frontmatter = yaml.load(header) if header else {}
        if isinstance(frontmatter, dict):
            headers = get_headers_from_frontmatter(frontmatter)
            header = headers["pyproject"] or headers["header"]
    return sanitize_script_metadata_config(
        script_metadata.loads(header) or {}, location=location
    )
