# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Annotated, Any, get_args, get_origin

from msgspec import Meta
from msgspec.structs import fields

from marimo._config.config import merge_config_dict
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


def _remove_paths(
    config: MutableMapping[str, Any], paths: tuple[ConfigPath, ...]
) -> None:
    for path in paths:
        target = config
        parents = []
        for key in path[:-1]:
            parents.append((target, key))
            nested = target.get(key)
            if not isinstance(nested, MutableMapping):
                break
            target = nested
        else:
            target.pop(path[-1], None)
            if len(path) == 2:
                for old, new in CONFIG_ALIASES.get(path[0], {}).items():
                    if new == path[1]:
                        target.pop(old, None)
            for parent, key in reversed(parents):
                if parent.get(key) == {}:
                    parent.pop(key, None)


def _remove_legacy_settings(header: str, paths: tuple[ConfigPath, ...]) -> str:
    import tomlkit

    match, text = script_metadata._manifest_text(header)
    if match is None or not paths:
        return header
    document = tomlkit.parse(text)
    tool = document.get("tool", {})
    if not isinstance(tool, MutableMapping):
        return header
    marimo = tool.get("marimo")
    if not isinstance(marimo, MutableMapping):
        return header
    _remove_paths(marimo, paths)
    if not marimo:
        tool.pop("marimo", None)
        if not tool:
            document.pop("tool", None)
    updated = tomlkit.dumps(document)
    if updated == text:
        return header
    # The presence of a script block selects its execution environment.
    block = script_metadata.wrap_block(updated)
    return script_metadata.replace_block(header, block)


def update_config_header(
    header: str,
    patch: dict[str, Any],
    *,
    markdown: bool = False,
    unset: tuple[ConfigPath, ...] = (),
) -> str:
    import tomlkit

    paths = (*config_paths(patch), *unset)
    if markdown:
        from marimo._utils import yaml
        from marimo._utils.inline_script_metadata import (
            get_headers_from_frontmatter,
        )

        frontmatter = yaml.load(header) if header else {}
        if not isinstance(frontmatter, dict):
            frontmatter = {"header": header}
        headers = get_headers_from_frontmatter(frontmatter)
        updated = update_config_header(headers["header"], patch, unset=unset)
        if updated:
            frontmatter["header"] = updated
        else:
            frontmatter.pop("header", None)
        if headers["pyproject"]:
            legacy = _remove_legacy_settings(headers["pyproject"], paths)
            if legacy != headers["pyproject"]:
                text = script_metadata._manifest_text(legacy)[1]
                frontmatter["pyproject"] = (
                    legacy
                    if str(frontmatter["pyproject"]).startswith("# /// script")
                    or not text.strip()
                    else text
                )
        for name in legacy_app_settings(paths):
            frontmatter.pop(name, None)
        return yaml.dump(frontmatter, sort_keys=False)

    header = _remove_legacy_settings(header, paths)
    match, text = script_metadata._manifest_text(header, block_type="marimo")
    if match is None and not patch:
        return header
    document = tomlkit.parse(text)
    _remove_paths(document, unset)
    for section, values in patch.items():
        table = document.setdefault(section, {})
        for key, value in values.items():
            for old, new in CONFIG_ALIASES.get(section, {}).items():
                if new == key:
                    table.pop(old, None)
            table[key] = value
    block = (
        script_metadata.wrap_block(
            tomlkit.dumps(document), block_type="marimo"
        )
        if document
        else ""
    )
    if match is not None:
        return script_metadata.replace_block(
            header, block, block_type="marimo"
        )
    if header.startswith("#!"):
        shebang, _, rest = header.partition("\n")
        return f"{shebang}\n{block}\n{rest}"
    return block + "\n" + header


def read_notebook_config(
    header: str, *, markdown: bool = False, location: str | None = None
) -> dict[str, Any]:
    from marimo._config.reader import sanitize_script_metadata_config

    legacy_header = header
    if markdown:
        from marimo._utils import yaml
        from marimo._utils.inline_script_metadata import (
            get_headers_from_frontmatter,
        )

        frontmatter = yaml.load(header) if header else {}
        if isinstance(frontmatter, dict):
            headers = get_headers_from_frontmatter(frontmatter)
            legacy_header = headers["pyproject"] or headers["header"]
            header = headers["header"]
    legacy = sanitize_script_metadata_config(
        script_metadata.loads(legacy_header) or {}, location=location
    )
    owned = sanitize_script_metadata_config(
        {
            "tool": {
                "marimo": script_metadata.loads(header, block_type="marimo")
                or {}
            }
        },
        location=location,
    )
    return merge_config_dict(legacy, owned)
