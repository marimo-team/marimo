# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from functools import cached_property, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, cast, get_args, get_origin

import msgspec

from marimo import _loggers
from marimo._config.config import (
    DEFAULT_CONFIG,
    PartialMarimoConfig,
    merge_config_dict,
    merge_default_config,
    parse_config,
)
from marimo._config.config_schema import (
    MarimoConfig,
    SharingConfig,
)
from marimo._config.deprecations import DEPRECATED_ENV_VARS
from marimo._config.provenance import (
    ConfigLayer,
    ConfigPath,
    ConfigSource,
    ResolvedConfig,
    env_var_name,
    format_config_source,
)
from marimo._config.reader import (
    ConfigReader,
    find_nearest_pyproject_toml,
    find_project_config,
    read_marimo_config,
    read_pyproject_marimo_config,
    strip_untrusted_config,
)
from marimo._config.resolver import (
    merge_config_patches,
    merge_resolved_configs,
    resolve_config,
    resolve_config_with_sources,
)
from marimo._config.schema_utils import config_leaf_types
from marimo._config.secrets import (
    redact_secrets_partial,
    remove_secret_placeholders,
)
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._config.store import ConfigStore
from marimo._config.utils import (
    drop_none_values,
    get_user_config_path,
    is_trusted_user_config_path,
)

LOGGER = _loggers.marimo_logger()

if TYPE_CHECKING:
    from collections.abc import Callable


def _validate_config(resolved: ResolvedConfig) -> None:
    try:
        MarimoConfig.from_dict(cast(dict[str, object], resolved.config))
    except (
        msgspec.ValidationError,
        TypeError,
        ValueError,
        AttributeError,
    ) as error:
        match = re.search(r" - at `\$(.*?)`$", str(error))
        # msgspec hides dictionary keys as [...] and indexes into lists whose
        # provenance is tracked as a single value.
        path = (
            [
                field or None
                for field, index in re.findall(
                    r"\.([^.[\]]+)|\[(\.\.\.|\d+)\]", match[1]
                )
                if not index.isdigit()
            ]
            if match
            else []
        )
        sources = dict.fromkeys(
            format_config_source(origin, source)
            for origin, source in resolved.origins.items()
            if all(
                field is None or field == key
                for field, key in zip(path, origin, strict=False)
            )
        )
        _warn_invalid_config(tuple(sources), str(error))


@lru_cache(maxsize=128)
def _warn_invalid_config(sources: tuple[str, ...], error: str) -> None:
    LOGGER.error(
        "Invalid configuration from %s: %s",
        ", ".join(sources),
        error,
        extra={"omit_log_prefix": True},
    )


def get_default_config_manager(
    *,
    current_path: str | None,
    script_reader: ScriptConfigReader | None = None,
) -> MarimoConfigManager:
    """
    Get the default config manager

    Args:
        current_path: The current path of the notebook, or a directory.
        Notebook paths supply notebook metadata and contextual dotenv defaults.
        Project configuration is discovered from the working directory.
        script_reader: Notebook input layer, when the caller already has one.
    """
    # Current path should be the notebook file
    # If it's not known, use the current working directory
    if current_path is None:
        current_path = os.getcwd()

    return MarimoConfigManager(
        UserConfigStore(),
        ProjectConfigReader(current_path, search_path=os.getcwd()),
        script_reader or ScriptConfigReader(current_path),
        EnvVarReader(deprecated=True),
        EnvVarReader(),
        # Always merged last; see SecurityConfigReader.
        SecurityConfigReader(),
    )


class MarimoConfigManager:
    def __init__(
        self,
        user_config_mgr: ConfigStore,
        *partials: ConfigReader,
    ) -> None:
        self.user_config_mgr = user_config_mgr
        # Security partials are pulled out and always merged last (after every
        # other partial, including any added by with_overrides()), so the
        # enforcements they apply cannot be re-enabled by a lower-priority
        # config source. See SecurityConfigReader.
        self.partials = tuple(
            p for p in partials if not isinstance(p, SecurityConfigReader)
        )
        self.security_partials = tuple(
            p for p in partials if isinstance(p, SecurityConfigReader)
        )

    @property
    def stores(self) -> dict[str, ConfigStore]:
        stores: dict[str, ConfigStore] = {}
        for reader in (
            self.user_config_mgr,
            *self.partials,
            *self.security_partials,
        ):
            if (
                isinstance(reader, ProjectConfigReader)
                and reader.config_path is None
            ):
                continue
            if isinstance(reader, ConfigStore):
                if reader.id in stores:
                    raise ValueError(
                        f"Duplicate configuration source ID: {reader.id}"
                    )
                stores[reader.id] = reader
        return stores

    # Convenience methods for common access patterns

    @cached_property
    def _config(self) -> MarimoConfig:
        return self.get_config()

    @property
    def is_auto_save_enabled(self) -> bool:
        return self._config.save.autosave == "after_delay"

    def get_user_config(self, *, hide_secrets: bool = True) -> MarimoConfig:
        """Get the user configuration"""
        config = resolve_config(
            DEFAULT_CONFIG.to_dict(),
            (self.user_config_mgr.read_layer().config,),
        )
        return parse_config(
            redact_secrets_partial(config) if hide_secrets else config
        )

    def get_config_overrides(
        self, *, hide_secrets: bool = True
    ) -> PartialMarimoConfig:
        """Get the configuration overrides

        Security partials are merged last, so the enforcements they apply
        cannot be overridden by any other config source.
        """
        config = self._read_overrides()
        return redact_secrets_partial(config) if hide_secrets else config

    def _read_overrides(self) -> PartialMarimoConfig:
        return merge_config_patches(
            reader.read_layer().config
            for reader in (*self.partials, *self.security_partials)
        )

    def get_config_defaults(
        self, *, hide_secrets: bool = True
    ) -> PartialMarimoConfig:
        """Get contextual fallbacks, merged beneath explicit configuration."""
        config = self._read_defaults()
        return redact_secrets_partial(config) if hide_secrets else config

    def _read_defaults(self) -> PartialMarimoConfig:
        return merge_config_patches(
            _contextual_defaults(reader)
            for reader in (*self.partials, *self.security_partials)
        )

    def get_config(self, *, hide_secrets: bool = True) -> MarimoConfig:
        """Get the configuration, by merging the user configuration and the configuration overrides"""
        return parse_config(
            self.get_config_with_sources(hide_secrets=hide_secrets).config
        )

    def get_config_with_sources(
        self, *, hide_secrets: bool = True
    ) -> ResolvedConfig:
        """Resolve settings and their winning sources without collapsing layers."""
        readers = (*self.partials, *self.security_partials)
        layers = [
            ConfigLayer(
                _contextual_defaults(reader),
                "inferred",
            )
            for reader in readers
        ]
        layers.append(
            ConfigLayer(
                DEFAULT_CONFIG.to_dict(),
                "default",
            )
        )
        layers.append(
            ConfigLayer(
                {
                    "package_management": {
                        "manager": DEFAULT_CONFIG.package_management.manager
                    }
                },
                "inferred",
            )
        )
        layers.append(self.user_config_mgr.read_layer())
        overrides = resolve_config_with_sources(
            reader.read_layer() for reader in readers
        )
        # Record-replacement merges are not associative. Preserve the existing
        # grouping of overrides before merging them with user settings.
        resolved = merge_resolved_configs(
            resolve_config_with_sources(layers), overrides
        )
        _validate_config(resolved)
        if hide_secrets:
            resolved.config = redact_secrets_partial(resolved.config)
        return resolved

    def save_config(
        self, config: MarimoConfig | PartialMarimoConfig
    ) -> MarimoConfig:
        """Save the configuration"""
        return self.user_config_mgr.save_config(config)

    def with_overrides(
        self, overrides: PartialMarimoConfig
    ) -> MarimoConfigManager:
        """Get a new config manager with the given overrides

        The new override is appended after the existing partials but before the
        security partials, which the constructor keeps last so they always win.
        """
        return self.with_partial(OverrideConfigReader(overrides))

    def with_partial(self, partial: ConfigReader) -> MarimoConfigManager:
        """Get a new config manager with the given partial reader layered on

        The source is read unmasked during resolution; masking is applied only
        when configuration values are returned to callers.
        """
        partials = list(self.partials)
        index = len(partials)
        if isinstance(partial, ScriptConfigReader):
            partials = [
                reader
                for reader in partials
                if not isinstance(reader, ScriptConfigReader)
            ]
            index = len(partials)
            index = next(
                (
                    i
                    for i, reader in enumerate(partials)
                    if isinstance(reader, (EnvVarReader, OverrideConfigReader))
                ),
                index,
            )
        partials.insert(index, partial)
        return MarimoConfigManager(
            self.user_config_mgr, *partials, *self.security_partials
        )


def _write_toml(path: Path, serialized: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            if path.exists():
                os.chmod(temporary, path.stat().st_mode & 0o777)
            stream.write(serialized)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class ProjectConfigReader(ConfigStore):
    """Read settings from the nearest project configuration file."""

    def __init__(
        self, start_path: str, *, search_path: str | None = None
    ) -> None:
        super().__init__(source_id="project", label="Project configuration")
        self.start_path = start_path
        self.config_path = find_project_config(search_path or start_path)

    @property
    def source(self) -> ConfigSource:
        return self.config_path if self.config_path is not None else "default"

    @property
    def _dotenv_root(self) -> Path:
        """Directory that relative `dotenv` paths resolve against.

        Use the selected config directory, falling back to the nearest
        pyproject or the notebook directory for script metadata.
        """
        if self.config_path is not None:
            return self.config_path.parent
        pyproject_path = find_nearest_pyproject_toml(self.start_path)
        if pyproject_path is not None:
            return pyproject_path.parent
        start_path = Path(self.start_path)
        return start_path if start_path.is_dir() else start_path.parent

    def read(self) -> PartialMarimoConfig:
        return copy.deepcopy(self._read_config())

    supports_null = False

    def edit(
        self,
        edit: Callable[[PartialMarimoConfig], None],
        *,
        request_id: str | None = None,
        paths: tuple[ConfigPath, ...] = (),
    ) -> None:
        import tomlkit

        if self.config_path is None:
            raise ValueError("No project configuration file")
        path = self.config_path.resolve(strict=True)
        document = tomlkit.parse(path.read_text(encoding="utf-8"))
        section = document
        if self.config_path.name == "pyproject.toml":
            section = document.get("tool", {}).get("marimo")
            if not isinstance(section, dict):
                raise ValueError("Missing tool.marimo table")
        edit(section)
        _write_toml(path, tomlkit.dumps(document))
        self._read_config.cache_clear()
        self.changed(request_id, paths)

    @lru_cache(maxsize=2)  # noqa: B019
    def _read_config(self) -> PartialMarimoConfig:
        try:
            if self.config_path is None:
                return {}
            project_config = (
                read_marimo_config(str(self.config_path))
                if self.config_path.name == "marimo.toml"
                else read_pyproject_marimo_config(self.config_path)
            )
            if project_config is None:
                return {}
            project_config = self._resolve_pythonpath(project_config)
            project_config = self._resolve_dotenv(project_config)
            project_config = self._resolve_custom_css(project_config)
            project_config = self._resolve_vimrc(project_config)
            # Project configuration is honoured apart from trust anchors.
            # Opening a notebook inside a project already means trusting that
            # project, so an allowlist here adds little protection.
            project_config = strip_untrusted_config(project_config)
        except Exception as e:
            LOGGER.error(
                'Could not load project configuration from %s: "%s"\n'
                "Settings from this file were skipped; other configuration sources still apply.",
                self.source,
                e,
                extra={"omit_log_prefix": True},
            )
            return {}

        return project_config

    def _resolve_pythonpath(
        self, config: PartialMarimoConfig
    ) -> PartialMarimoConfig:
        if self.config_path is None:
            return config

        if "runtime" not in config:
            return config

        if "pythonpath" not in config["runtime"]:
            return config

        pythonpath = config["runtime"]["pythonpath"]

        if not isinstance(pythonpath, list):
            return config

        resolved_pythonpath = [
            str((self.config_path.parent / path).absolute())
            for path in pythonpath
        ]
        return {
            **config,
            "runtime": {
                **config["runtime"],
                "pythonpath": resolved_pythonpath,
            },
        }

    def _resolve_dotenv(
        self, config: PartialMarimoConfig
    ) -> PartialMarimoConfig:
        runtime = config.get("runtime", {})
        if "dotenv" not in runtime:
            # The manager supplies contextual defaults below explicit settings.
            return config
        dotenv = runtime["dotenv"]

        if not isinstance(dotenv, list):
            return config

        root = self._dotenv_root
        resolved_dotenv = [str((root / path).absolute()) for path in dotenv]
        return {**config, "runtime": {**runtime, "dotenv": resolved_dotenv}}

    def _resolve_custom_css(
        self, config: PartialMarimoConfig
    ) -> PartialMarimoConfig:
        if self.config_path is None:
            return config

        if "display" not in config:
            return config

        display = config["display"]
        custom_css = display.get("custom_css")

        if not isinstance(custom_css, list):
            return config

        resolved_custom_css: list[str] = []
        for path in custom_css:
            try:
                expanded_path = Path(path).expanduser()
            except RuntimeError as e:
                LOGGER.warning(
                    "Failed to resolve custom CSS file %s: %s", path, e
                )
                continue
            resolved_custom_css.append(
                str((self.config_path.parent / expanded_path).absolute())
            )
        return {
            **config,
            "display": {**display, "custom_css": resolved_custom_css},
        }

    def _resolve_vimrc(
        self, config: PartialMarimoConfig
    ) -> PartialMarimoConfig:
        if self.config_path is None:
            return config

        if "keymap" not in config:
            return config

        keymap = config["keymap"]
        vimrc = keymap.get("vimrc")

        if not isinstance(vimrc, str):
            return config

        resolved_vimrc = str((self.config_path.parent / vimrc).absolute())
        return {
            **config,
            "keymap": {**keymap, "vimrc": resolved_vimrc},
        }


class EnvVarReader(ConfigReader):
    """Read `MARIMO_<PATH>` overrides for schema-declared leaves."""

    def __init__(self, *, deprecated: bool = False) -> None:
        self.deprecated = deprecated

    @property
    def source(self) -> ConfigSource:
        return "deprecated_env_var" if self.deprecated else "env_var"

    def read(
        self, *, paths: tuple[ConfigPath, ...] | None = None
    ) -> PartialMarimoConfig:
        """Read schema-declared leaves, skipping malformed environment values."""
        config: dict[str, Any] = {}
        for path, annotation in config_leaf_types(MarimoConfig).items():
            if paths is not None and path not in paths:
                continue
            canonical = env_var_name(path)
            key = (
                DEPRECATED_ENV_VARS.get(path) if self.deprecated else canonical
            )
            if key is None:
                continue
            raw = os.environ.get(key)
            if raw is None:
                continue
            # TODO: Remove legacy environment-variable support in marimo 1.0.
            if self.deprecated:
                LOGGER.warning(
                    "Environment variable %s is deprecated and will be removed "
                    "in marimo 1.0. Use %s instead.",
                    key,
                    canonical,
                    extra={"omit_log_prefix": True},
                )
                # The canonical name wins even when its value is malformed.
                if canonical in os.environ:
                    continue
            try:
                # Preserve strings verbatim; use JSON for collections and null.
                if self.deprecated and (
                    any(
                        variant is int
                        or (
                            get_origin(variant) is Annotated
                            and get_args(variant)[0] is int
                        )
                        for variant in (get_args(annotation) or (annotation,))
                    )
                ):
                    value: Any = int(raw)
                elif raw == "null" and type(None) in get_args(annotation):
                    value = None
                else:
                    try:
                        value = msgspec.convert(
                            raw, type=annotation, strict=False
                        )
                    except msgspec.ValidationError:
                        value = json.loads(raw)
                partial: dict[str, Any] = {}
                current = partial
                for component in path[:-1]:
                    current = current.setdefault(component, {})
                current[path[-1]] = value
                # Validate just this override, including legacy MCP normalization.
                MarimoConfig.from_dict(partial)
            except (ValueError, TypeError):
                LOGGER.warning(
                    "Ignoring malformed configuration value from %s. "
                    "This environment override was skipped; "
                    "run `marimo config describe` for accepted types.",
                    key,
                    extra={"omit_log_prefix": True},
                )
                continue
            current = config
            for component in path[:-1]:
                current = current.setdefault(component, {})
            current[path[-1]] = value
        return cast(PartialMarimoConfig, config)


class SecurityConfigReader(ConfigReader):
    """Machine-wide security enforcements that always take precedence.

    `MarimoConfigManager` merges partials of this type last, after every other
    config source (including any added by `with_overrides()`), so the
    enforcements they apply cannot be re-enabled by a user, project, script,
    env, or runtime override. Intended for restrictions set by infra admins
    outside the user's control, e.g. in a devpod or container spec.

    This is the surface area for future required enforcements; today it only
    handles `MARIMO_RESTRICT_SHARING`.
    """

    @property
    def source(self) -> ConfigSource:
        return "MARIMO_RESTRICT_SHARING"

    def read(self) -> PartialMarimoConfig:
        config: PartialMarimoConfig = {}
        if GLOBAL_SETTINGS.RESTRICT_SHARING:
            # Hide every external code-sharing affordance (shareable WASM
            # links, molab, HTML publishing) across all notebook sessions.
            # See GLOBAL_SETTINGS.RESTRICT_SHARING. Derive the keys from the
            # schema so any future sharing target is disabled automatically;
            # every key in SharingConfig is a boolean that hides the affordance
            # when False.
            config["sharing"] = cast(
                SharingConfig,
                dict.fromkeys(SharingConfig.__annotations__, False),
            )
        return config


class ScriptConfigReader(ConfigReader):
    """Read the script configuration following PEP 723

    This looks like a pyproject.toml serialized as a comment in the header
    of the script.
    """

    def __init__(
        self,
        filename: str | None,
        *,
        app_options: dict[str, Any] | None = None,
    ) -> None:
        self.filename = filename
        self.app_options = app_options

    @property
    def source(self) -> ConfigSource:
        return Path(self.filename) if self.filename is not None else "default"

    def read(self) -> PartialMarimoConfig:
        return copy.deepcopy(self._read_config())

    def _parse_config(
        self, header: str, options: dict[str, Any]
    ) -> PartialMarimoConfig:
        from marimo._config.deprecations import (
            app_config_patch,
            warn_deprecated_fields,
        )
        from marimo._config.notebook import read_notebook_config

        metadata = read_notebook_config(
            header,
            markdown=bool(
                self.filename and self.filename.endswith((".md", ".qmd"))
            ),
            location=self.filename,
        )
        warn_deprecated_fields(ConfigLayer(metadata, self.source))
        return merge_config_dict(app_config_patch(options), metadata)

    @lru_cache(maxsize=2)  # noqa: B019
    def _read_config(self) -> PartialMarimoConfig:
        from marimo._config.deprecations import app_config_patch

        if self.filename is None:
            return app_config_patch(self.app_options or {})
        try:
            filepath = Path(self.filename)
            if not filepath.is_file():
                return app_config_patch(self.app_options or {})

            from marimo._session.notebook.serializer import (
                get_notebook_serializer,
            )

            script_content = filepath.read_text(encoding="utf-8")
            serializer = get_notebook_serializer(
                filepath, contents=script_content, default=".py"
            )
            from marimo._ast.parse import MarimoFileError

            try:
                notebook = serializer.deserialize(
                    script_content, str(filepath)
                )
            except MarimoFileError:
                notebook = None
            header = (
                script_content
                if filepath.suffix == ".py"
                else (
                    notebook.header.value
                    if notebook and notebook.header
                    else ""
                )
            )
            marimo_config = self._parse_config(
                header,
                self.app_options
                if self.app_options is not None
                else notebook.app.options
                if notebook
                else {},
            )

            marimo_config = ProjectConfigReader(self.filename)._resolve_dotenv(
                marimo_config
            )

            # PEP 723 script metadata cannot anchor cache-signing trust.
            marimo_config = strip_untrusted_config(marimo_config)

        except Exception as e:
            LOGGER.error(
                'Could not load script configuration from %s: "%s"\n'
                "Settings from this file were skipped; other configuration sources still apply.",
                self.source,
                e,
                extra={"omit_log_prefix": True},
            )
            return {}

        return marimo_config


class UserConfigStore(ConfigStore):
    """Read and write the user configuration"""

    supports_null = False

    def __init__(self) -> None:
        super().__init__(source_id="user", label="User configuration")

    def edit(
        self,
        edit: Callable[[PartialMarimoConfig], None],
        *,
        request_id: str | None = None,
        paths: tuple[ConfigPath, ...] = (),
    ) -> None:
        import tomlkit

        path = Path(self.get_config_path()).resolve()
        try:
            document = tomlkit.parse(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            document = tomlkit.document()
        edit(document)
        _write_toml(path, tomlkit.dumps(document))
        self.changed(request_id, paths)

    @property
    def source(self) -> ConfigSource:
        try:
            return Path(self.get_config_path())
        except OSError:
            return "default"

    def save_config(
        self, config: MarimoConfig | PartialMarimoConfig
    ) -> MarimoConfig:
        import tomlkit

        config_path = self.get_config_path()
        try:
            existing_config = self._load_config(config_path)
        except (OSError, ValueError) as e:
            raise ValueError(
                f"Cannot save configuration to {config_path}: "
                f'the existing file could not be read: "{e}". '
                "Fix the file before saving settings. The file was not changed."
            ) from e
        LOGGER.info("Saving user configuration to %s", config_path)
        # Remove the secret placeholders from the incoming config
        config = remove_secret_placeholders(
            config.to_dict() if isinstance(config, MarimoConfig) else config
        )
        # Merge the current config with the new config
        current_config = resolve_config(
            DEFAULT_CONFIG.to_dict(), (existing_config,)
        )
        # Reject invalid edits without rejecting unrelated invalid disk values.
        candidate = merge_config_dict(
            parse_config(current_config).to_dict(), copy.deepcopy(config)
        )
        drop_none_values(candidate)
        validated_config = merge_default_config(candidate)

        merged = merge_config_dict(current_config, config)
        # None-as-delete: any key whose merged value is None (typically because
        # the incoming config explicitly sent null) is removed from disk. Lets
        # the UI clear optional scalars (e.g. ai.max_tokens) without a separate
        # delete primitive.
        drop_none_values(merged)
        serialized = tomlkit.dumps(merged, sort_keys=True)

        Path(config_path).parent.mkdir(parents=True, exist_ok=True)
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(serialized)

        self.changed()
        return validated_config

    def read(self) -> PartialMarimoConfig:
        """Read explicit user settings without applying defaults or masking."""
        try:
            path = self.get_config_path()
        except OSError as e:
            LOGGER.warning(
                "Encountered error when searching for config: %s", e
            )
            return {}

        try:
            return cast(
                PartialMarimoConfig, copy.deepcopy(self._load_config(path))
            )
        except Exception as e:
            LOGGER.error(
                'Could not load configuration from %s: "%s"\n'
                "Settings from this file were skipped; other configuration sources still apply.",
                path,
                e,
                extra={"omit_log_prefix": True},
            )
            return {}

    def get_config_path(self) -> str:
        from marimo._utils.xdg import marimo_config_path

        try:
            path = get_user_config_path()
        except OSError as e:
            LOGGER.warning("Could not search for user configuration: %s", e)
            path = None
        return path or str(marimo_config_path())

    def _load_config(self, path: str) -> PartialMarimoConfig:
        """Read and sanitize a file, returning empty settings only if it is missing."""
        LOGGER.debug("Using config at %s", path)
        try:
            user_config = read_marimo_config(path)
        except FileNotFoundError:
            return {}
        if not is_trusted_user_config_path(path):
            # Workspace configuration cannot establish cache-signing trust.
            user_config = strip_untrusted_config(
                user_config, is_user_layer=True
            )
        return user_config


class OverrideConfigReader(ConfigReader):
    """Read the configuration, with overrides"""

    def __init__(self, override_config: PartialMarimoConfig) -> None:
        self.override_config = copy.deepcopy(override_config)

    def read(self) -> PartialMarimoConfig:
        return copy.deepcopy(self.override_config)


class CLIConfigReader(OverrideConfigReader):
    """Invocation-only settings supplied by CLI flags or --config."""

    @property
    def source(self) -> ConfigSource:
        return "cli"


def _contextual_defaults(reader: ConfigReader) -> PartialMarimoConfig:
    """Infer fallback dotenv paths; the runtime loads the selected files later."""
    if isinstance(reader, ScriptConfigReader):
        if reader.filename is None:
            return {}
        start_path = Path(reader.filename)
    elif isinstance(reader, ProjectConfigReader):
        start_path = Path(reader.start_path)
    else:
        return {}

    pyproject_path = find_nearest_pyproject_toml(start_path)
    root = start_path if start_path.is_dir() else start_path.parent
    if pyproject_path is not None:
        root = pyproject_path.parent
    if pyproject_path is None and _is_home_directory(root):
        # Avoid exposing ~/.env merely because a workspace opened at home.
        return {}
    dotenv = (root / ".env").absolute()
    return cast(
        PartialMarimoConfig,
        {"runtime": {"dotenv": [str(dotenv)] if dotenv.is_file() else []}},
    )


def _is_home_directory(path: Path) -> bool:
    home = os.path.expanduser("~")
    if home == "~":
        return False
    return os.path.realpath(path) == os.path.realpath(home)
