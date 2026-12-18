# Copyright 2026 Marimo. All rights reserved.
"""Typed configuration settings, defaults, and field metadata."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from msgspec import UNSET, Meta, UnsetType, field

from marimo._config.packages import infer_package_manager
from marimo._config.schema_utils import Config
from marimo._config.types import (
    CacheLoader,
    CacheVerification,
    CopilotMode,
    ExecutionType,
    ExportType,
    GuiEventLoopType,
    OnCellChangeType,
    SqlOutputType,
    StoreKey,
    Theme,
    WidthType,
)


class CompletionConfig(Config, kw_only=True):
    """Configuration for code completion.

    Settings for code completion in the marimo editor."""

    activate_on_typing: Annotated[
        bool,
        Meta(
            description="if `False`, completion won't activate until the completion hotkey is entered"
        ),
    ] = True
    signature_hint_on_typing: Annotated[
        bool,
        Meta(
            description="if `False`, signature hint won't be shown when typing"
        ),
    ] = False
    copilot: Annotated[
        bool | Literal["github", "custom"],
        Meta(description='one of `"github"` or `"custom"`'),
    ] = False
    auto_close_pairs: Annotated[
        bool,
        Meta(
            description="if `False`, typing an opening bracket, parenthesis, or quote will not automatically insert the closing character"
        ),
    ] = True
    api_key: Annotated[
        str | UnsetType | None,
        Meta(
            description="Deprecated completion API key. Use an AI provider configuration instead.",
            extra={"sensitive": True, "deprecated": True},
            extra_json_schema={"deprecated": True},
        ),
    ] = UNSET
    model: Annotated[
        str | UnsetType | None,
        Meta(
            description="Deprecated completion model. Use ai.models.autocomplete_model instead.",
            extra={"deprecated": True},
            extra_json_schema={"deprecated": True},
        ),
    ] = UNSET
    base_url: Annotated[
        str | UnsetType | None,
        Meta(
            description="Deprecated completion API endpoint. Use an AI provider configuration instead.",
            extra={"deprecated": True},
            extra_json_schema={"deprecated": True},
        ),
    ] = UNSET


class SaveConfig(Config, kw_only=True):
    """Configuration for saving."""

    autosave: Annotated[
        Literal["off", "after_delay"],
        Meta(description='one of `"off"` or `"after_delay"`'),
    ] = "after_delay"
    autosave_delay: Annotated[
        int,
        Meta(description="Delay in milliseconds before automatically saving."),
    ] = 1000
    format_on_save: Annotated[
        bool, Meta(description="if `True`, format the code on save")
    ] = False


class KeymapConfig(Config, kw_only=True):
    """Configuration for keymaps."""

    preset: Annotated[
        Literal["default", "vim"],
        Meta(description='one of `"default"` or `"vim"`'),
    ] = "default"
    overrides: Annotated[
        dict[str, str],
        Meta(description="a dict of keymap actions to their keymap override"),
    ] = field(default_factory=dict)
    vimrc: Annotated[
        str | UnsetType | None,
        Meta(description="path to a vimrc file to load keymaps from"),
    ] = UNSET
    destructive_delete: Annotated[
        bool | UnsetType,
        Meta(description="if `True`, allows deleting cells with content."),
    ] = UNSET


class VenvConfig(Config, kw_only=True):
    """Configuration for an external Python environment in edit mode.

    Launches the notebook kernel in an existing virtualenv. Applies to
    single notebooks and directories when editing without `--sandbox`."""

    path: Annotated[
        str | None,
        Meta(
            description="path to a virtualenv directory (absolute or relative to pyproject.toml)"
        ),
    ] = None
    writable: Annotated[
        bool,
        Meta(
            description="if true, marimo will manage script metadata (inline dependencies). Defaults to false."
        ),
    ] = False


class RuntimeConfig(Config, kw_only=True):
    """Configuration for runtime."""

    auto_instantiate: Annotated[
        bool,
        Meta(
            description="if `False`, cells won't automatically run on startup. This only applies when editing a notebook, and not when running as an application."
        ),
    ] = False
    auto_reload: Annotated[
        Literal["off", "lazy", "autorun"],
        Meta(
            description="If `lazy`, mark cells importing modified modules as stale; if `autorun`, automatically run affected cells. Similar to IPython's %autoreload extension, with dependency-aware execution."
        ),
    ] = "off"
    reactive_tests: Annotated[
        bool,
        Meta(
            description="If `True`, automatically run pytest on cells containing only test functions and test classes."
        ),
    ] = True
    on_cell_change: Annotated[
        OnCellChangeType,
        Meta(
            description="if `lazy`, cells will be marked stale when their ancestors run but won't autorun; if `autorun`, cells will automatically run when their ancestors run."
        ),
    ] = "autorun"
    watcher_on_save: Annotated[
        Literal["lazy", "autorun"],
        Meta(
            description='how to handle file changes when saving. `"lazy"` marks affected cells as stale, `"autorun"` automatically runs affected cells.'
        ),
    ] = "lazy"
    output_max_bytes: Annotated[
        int,
        Meta(
            description="the maximum size in bytes of cell outputs; larger values may affect frontend performance"
        ),
    ] = 8_000_000
    serve_cached_sessions_in_apps: Annotated[
        bool,
        Meta(
            description="if `True`, initialize applications with session cache."
        ),
    ] = False
    std_stream_max_bytes: Annotated[
        int,
        Meta(
            description="the maximum size in bytes of console outputs; larger values may affect frontend performance"
        ),
    ] = 1_000_000
    pythonpath: Annotated[
        list[str],
        Meta(
            description="a list of directories to add to the Python search path. Directories will be added to the head of sys.path. Similar to the `PYTHONPATH` environment variable, the directories will be included in where Python will look for imported modules."
        ),
    ] = field(default_factory=list)
    dotenv: Annotated[
        list[str] | UnsetType,
        Meta(
            description=(
                "Override .env discovery with a list of files to load. Use an empty list to skip .env loading entirely. In project settings and script metadata, paths are relative to the project folder, or the notebook's folder if there is no project. In user settings, paths must be absolute."
            ),
            extra={"sensitive": True},
        ),
    ] = UNSET
    sql_default_limit: Annotated[
        Annotated[int, Meta(ge=0)] | UnsetType | None,
        Meta(
            description="Default maximum number of SQL result rows when a query has no LIMIT. Must be non-negative; None means no limit."
        ),
    ] = UNSET
    default_sql_output: Annotated[
        SqlOutputType,
        Meta(
            description='the default output format for SQL queries. Can be one of: `"auto"`, `"native"`, `"polars"`, `"lazy-polars"`, or `"pandas"`.'
        ),
    ] = "auto"
    default_auto_download: Annotated[
        list[ExportType],
        Meta(
            description="an Optional list of export types to automatically snapshot your notebook as: `html`, `markdown`, `ipynb`."
        ),
    ] = field(default_factory=list)
    default_csv_encoding: Annotated[
        str, Meta(description="the default encoding for CSV exports.")
    ] = "utf-8"
    show_tracebacks: Annotated[
        bool,
        Meta(
            description="if `True`, show detailed error tracebacks in run mode. When enabled, exceptions will display a clickable toast that opens a modal with the full traceback.",
            extra={"cli_flag": ["--show-tracebacks", "--no-show-tracebacks"]},
        ),
    ] = False
    gui_event_loop: Annotated[
        GuiEventLoopType | None,
        Meta(
            description="integrate a GUI toolkit's event loop with the kernel, so that windows opened by GUI libraries (Qt, and libraries built on it such as napari or MNE-Python) stay responsive while the kernel is idle. Currently only `\"qt\"` is supported; it requires `qasync` and a Qt binding (e.g. PySide6) to be installed in the kernel's environment. Only supported when editing a notebook, not when running as an application."
        ),
    ] = None
    execution_type: Annotated[
        ExecutionType | UnsetType,
        Meta(description="Cell declaration handling: relaxed or strict."),
    ] = UNSET
    cache_cells: Annotated[
        bool,
        Meta(description="Enable experimental automatic cell caching."),
    ] = False
    pin_modules: Annotated[
        bool,
        Meta(description="Pin imported modules when caching cells."),
    ] = True


class DisplayConfig(Config, kw_only=True):
    """Configuration for display."""

    theme: Annotated[
        Theme, Meta(description='`"light"`, `"dark"`, or `"system"`')
    ] = "light"
    code_editor_font_size: Annotated[
        int | float, Meta(description="font size for the code editor")
    ] = 14
    cell_output: Annotated[
        Literal["above", "below"], Meta(description='`"above"` or `"below"`')
    ] = "below"
    default_width: Annotated[
        WidthType, Meta(description="Default notebook width.")
    ] = "medium"
    dataframes: Annotated[
        Literal["rich", "plain"], Meta(description='`"rich"` or `"plain"`')
    ] = "rich"
    custom_css: Annotated[
        list[str] | UnsetType,
        Meta(description="list of paths to custom CSS files"),
    ] = UNSET
    default_table_page_size: Annotated[
        int, Meta(description="default number of rows to display in tables")
    ] = 10
    default_table_max_columns: Annotated[
        int,
        Meta(
            description="default maximum number of columns to display in tables"
        ),
    ] = 50
    reference_highlighting: Annotated[
        bool,
        Meta(description="if `True`, highlight reactive variable references"),
    ] = True
    code_lens: Annotated[
        bool,
        Meta(
            description="if `True`, show inline icons in cell editors linking datasources, storage buckets, and caches to their panels"
        ),
    ] = True
    locale: Annotated[
        str | UnsetType | None,
        Meta(
            description='locale for date formatting and internationalization (e.g., "en-US", "en-GB", "de-DE")'
        ),
    ] = UNSET


class FormattingConfig(Config, kw_only=True):
    """Configuration for code formatting."""

    line_length: Annotated[int, Meta(description="max line length")] = 79
    infer_types: Annotated[
        Literal["off", "jedi"],
        Meta(description="infer type annotations for cell parameters on save"),
    ] = "off"


class ServerConfig(Config, kw_only=True):
    """Configuration for the server."""

    host: Annotated[
        str,
        Meta(description="Host to bind to.", extra={"cli_flag": ["--host"]}),
    ] = "127.0.0.1"
    port: Annotated[
        Annotated[int, Meta(ge=0, le=65535)] | None,
        Meta(
            description="Port to bind to (0-65535). If unset or 0, find an available port.",
            extra={"cli_flag": ["--port", "-p"]},
        ),
    ] = None
    proxy: Annotated[
        str | None,
        Meta(
            description="Address of the reverse proxy.",
            extra={"cli_flag": ["--proxy"]},
        ),
    ] = None
    base_url: Annotated[
        str,
        Meta(
            description="Base URL for the server, starting with / and without a trailing slash.",
            extra={"cli_flag": ["--base-url"]},
        ),
    ] = ""
    allow_origins: Annotated[
        list[str],
        Meta(
            description="Allowed origins for HTTP and WebSocket connections.",
            extra={"cli_flag": ["--allow-origins"]},
        ),
    ] = field(default_factory=list)
    headless: Annotated[
        bool,
        Meta(
            description="Do not launch a browser.",
            extra={"cli_flag": ["--headless"]},
        ),
    ] = False
    watch: Annotated[
        bool,
        Meta(
            description="Watch notebook files for changes; reload code in edit mode or the application in run mode.",
            extra={"cli_flag": ["--watch"]},
        ),
    ] = False
    skew_protection: Annotated[
        bool,
        Meta(
            description="Enable protection against frontend and server version mismatches.",
            extra={"cli_flag": ["--skew-protection", "--no-skew-protection"]},
        ),
    ] = True
    timeout: Annotated[
        float | None,
        Meta(
            description="Shut down after this many minutes without a connection.",
            extra={"cli_flag": ["--timeout"]},
        ),
    ] = None
    session_ttl: Annotated[
        int | UnsetType | None,
        Meta(
            description="Seconds before closing a disconnected session. Defaults to unlimited in edit mode and 120 in run mode; null means unlimited.",
            extra={"cli_flag": ["--session-ttl"]},
        ),
    ] = UNSET
    token: Annotated[
        bool | UnsetType,
        Meta(
            description="Enable token authentication. Defaults to true in edit mode and false in run mode.",
            extra={"cli_flag": ["--token", "--no-token"]},
        ),
    ] = UNSET
    token_password: Annotated[
        str | None,
        Meta(
            description="Password used for token authentication. Mutually exclusive with token_password_file.",
            extra={"cli_flag": ["--token-password"], "sensitive": True},
        ),
    ] = None
    token_password_file: Annotated[
        str | None,
        Meta(
            description="File containing the token password, or - to read from stdin. Mutually exclusive with token_password.",
            extra={"cli_flag": ["--token-password-file"], "sensitive": True},
        ),
    ] = None
    include_code: Annotated[
        bool,
        Meta(
            description="Send notebook source code to clients in run mode. Edit mode always includes code.",
            extra={"cli_flag": ["--include-code"]},
        ),
    ] = False
    redirect_console_to_browser: Annotated[
        bool,
        Meta(
            description="Redirect console output to the browser. This option only applies to run mode. Edit mode always redirects output to the browser.",
            extra={"cli_flag": ["--redirect-console-to-browser"]},
        ),
    ] = False

    skip_update_check: Annotated[
        bool,
        Meta(
            description="Skip checking for marimo updates when starting the editor.",
            extra={"cli_flag": ["--skip-update-check"]},
        ),
    ] = False
    session_cookie_secure: Annotated[
        bool,
        Meta(
            description="Only send session cookies over HTTPS. Enable when serving behind TLS."
        ),
    ] = False
    session_cookie_partitioned: Annotated[
        bool,
        Meta(
            description="Use partitioned cookies for cross-site HTTPS embeds. Implies SameSite=None and Secure."
        ),
    ] = False
    session_secret: Annotated[
        str | None,
        Meta(
            description="Secret used to sign session cookies and to derive the default `marimo run` auth token. Set a stable value to preserve sessions and tokens across restarts or replicas; otherwise a random secret is generated per process.",
            extra={"sensitive": True},
        ),
    ] = None
    browser: Annotated[
        Literal["default"] | str,
        Meta(
            description='the web browser to use. `"default"` or a browser registered with Python\'s webbrowser module (eg, `"firefox"` or `"chrome"`)'
        ),
    ] = "default"
    follow_symlink: Annotated[
        bool,
        Meta(
            description="if true, the server will follow symlinks it finds inside its static assets directory."
        ),
    ] = False
    disable_file_downloads: Annotated[
        bool,
        Meta(
            description="if true, the file download button will be hidden in the file explorer."
        ),
    ] = False
    transport: Annotated[
        Literal["websocket", "sse"] | UnsetType,
        Meta(
            description='experimental. The transport used to stream kernel messages to the frontend, typically set with the `MARIMO_SERVER_TRANSPORT` environment variable. `"websocket"` (default) uses the `/ws` WebSocket endpoint; `"sse"` uses server-sent events over HTTP, for deployments behind proxies or services that do not support WebSockets. The terminal and LSP still require WebSockets.'
        ),
    ] = UNSET


class PackageManagementConfig(Config, kw_only=True):
    """Configuration options for package management."""

    manager: Annotated[
        Literal["pip", "rye", "uv", "poetry", "pixi"],
        Meta(description="the package manager to use"),
    ] = field(default_factory=infer_package_manager)


class AiModelConfig(Config, kw_only=True):
    """Configuration options for an AI model."""

    chat_model: Annotated[
        str | None,
        Meta(description="the model to use for chat completions"),
    ] = None
    edit_model: Annotated[
        str | None,
        Meta(description="the model to use for edit completions"),
    ] = None
    autocomplete_model: Annotated[
        str | None,
        Meta(description="the model to use for code completion/autocomplete"),
    ] = None
    displayed_models: Annotated[
        list[str], Meta(description="a list of models to display in the UI")
    ] = field(default_factory=list)
    custom_models: Annotated[
        list[str],
        Meta(
            description="a list of custom models to use that are not from the default list"
        ),
    ] = field(default_factory=list)


class AiConfig(Config, kw_only=True):
    """Configuration options for AI."""

    enabled: Annotated[
        bool,
        Meta(
            description="if `False`, hide AI actions and panels in the marimo UI"
        ),
    ] = True
    rules: Annotated[
        str,
        Meta(
            description="custom rules to include in all AI completion prompts"
        ),
    ] = ""
    max_tokens: Annotated[
        int | None,
        Meta(
            description="the maximum number of tokens to use in AI completions"
        ),
    ] = None
    mode: Annotated[
        CopilotMode,
        Meta(
            description='notebook access for the built-in assistant: `"ask"` (read only), `"agent"` (suggest edits), or `"code_mode"` (full access). Defaults to `"ask"`.'
        ),
    ] = "ask"
    inline_tooltip: Annotated[
        bool | UnsetType,
        Meta(description="if `True`, enable inline AI tooltip suggestions"),
    ] = UNSET
    allow_provider_config: Annotated[
        bool,
        Meta(
            description="if `False`, lock provider setup in the settings UI, making them read-only. Users cannot bring their own credentials or add custom providers. Default `True`."
        ),
    ] = True
    models: Annotated[
        AiModelConfig, Meta(description="the models to use for AI completions")
    ] = field(default_factory=AiModelConfig)
    open_ai: Annotated[
        OpenAiConfig | UnsetType, Meta(description="the OpenAI config")
    ] = UNSET
    anthropic: Annotated[
        AnthropicConfig | UnsetType, Meta(description="the Anthropic config")
    ] = UNSET
    google: Annotated[
        GoogleAiConfig | UnsetType, Meta(description="the Google AI config")
    ] = UNSET
    bedrock: Annotated[
        BedrockConfig | UnsetType, Meta(description="the Bedrock config")
    ] = UNSET
    azure: Annotated[
        OpenAiConfig | UnsetType, Meta(description="the Azure config")
    ] = UNSET
    ollama: Annotated[
        OpenAiConfig | UnsetType, Meta(description="the Ollama config")
    ] = UNSET
    github: Annotated[
        GitHubConfig | UnsetType, Meta(description="the GitHub Copilot config")
    ] = UNSET
    openrouter: Annotated[
        OpenAiConfig | UnsetType, Meta(description="the OpenRouter config")
    ] = UNSET
    wandb: Annotated[
        OpenAiConfig | UnsetType,
        Meta(description="the Weights & Biases config"),
    ] = UNSET
    opencode_go: Annotated[
        OpenAiConfig | UnsetType, Meta(description="the OpenCode Go config")
    ] = UNSET
    custom_providers: Annotated[
        dict[str, OpenAiConfig],
        Meta(description="a dict of custom OpenAI-compatible providers"),
    ] = field(default_factory=dict)
    open_ai_compatible: Annotated[
        OpenAiConfig | UnsetType,
        Meta(
            description="the OpenAI-compatible config (deprecated, use custom_providers)",
            extra={"deprecated": True},
            extra_json_schema={"deprecated": True},
        ),
    ] = UNSET


class OpenAiConfig(Config, kw_only=True):
    """Configuration options for OpenAI or OpenAI-compatible services."""

    api_key: Annotated[
        str | UnsetType,
        Meta(
            description="the OpenAI API key or an `env:` reference",
            extra={"sensitive": True},
        ),
    ] = UNSET
    base_url: Annotated[
        str | UnsetType, Meta(description="the base URL for the API")
    ] = UNSET
    project: Annotated[
        str | UnsetType, Meta(description="the project ID for the OpenAI API")
    ] = UNSET
    ssl_verify: Annotated[
        bool | UnsetType,
        Meta(
            description="Whether to verify TLS certificates for the API client."
        ),
    ] = UNSET
    ca_bundle_path: Annotated[
        str | UnsetType,
        Meta(
            description="custom ca bundle to be used for verifying SSL certificates. Used to create custom SSL context for httpx client"
        ),
    ] = UNSET
    client_pem: Annotated[
        str | UnsetType,
        Meta(
            description="Path to a client PEM certificate for authenticating API requests."
        ),
    ] = UNSET
    extra_headers: Annotated[
        dict[str, str] | UnsetType,
        Meta(
            description="extra headers to be passed to the OpenAI client",
            extra={"sensitive": True},
        ),
    ] = UNSET
    model: Annotated[
        str | UnsetType,
        Meta(
            description="Deprecated chat model. Use ai.models.chat_model instead.",
            extra={"deprecated": True},
            extra_json_schema={"deprecated": True},
        ),
    ] = UNSET


class AnthropicConfig(Config, kw_only=True):
    """Configuration options for Anthropic."""

    api_key: Annotated[
        str | UnsetType,
        Meta(
            description="the Anthropic API key or an `env:` reference",
            extra={"sensitive": True},
        ),
    ] = UNSET


class GoogleAiConfig(Config, kw_only=True):
    """Configuration options for Google AI."""

    api_key: Annotated[
        str | UnsetType,
        Meta(
            description="the Google AI API key or an `env:` reference",
            extra={"sensitive": True},
        ),
    ] = UNSET


class BedrockConfig(Config, kw_only=True):
    """Configuration options for Bedrock."""

    profile_name: Annotated[
        str | UnsetType, Meta(description="the AWS profile to use")
    ] = UNSET
    region_name: Annotated[
        str | UnsetType, Meta(description="the AWS region to use")
    ] = UNSET
    aws_access_key_id: Annotated[
        str | UnsetType,
        Meta(description="the AWS access key ID", extra={"sensitive": True}),
    ] = UNSET
    aws_secret_access_key: Annotated[
        str | UnsetType,
        Meta(
            description="the AWS secret access key", extra={"sensitive": True}
        ),
    ] = UNSET


class GitHubConfig(Config, kw_only=True):
    """Configuration options for GitHub Copilot."""

    api_key: Annotated[
        str | UnsetType,
        Meta(
            description="a GitHub Copilot token or an `env:` reference",
            extra={"sensitive": True},
        ),
    ] = UNSET
    base_url: Annotated[
        str | UnsetType,
        Meta(description="the base URL for the GitHub Copilot API"),
    ] = UNSET
    copilot_settings: Annotated[
        dict[str, Any] | UnsetType,
        Meta(
            description="configuration settings for GitHub Copilot LSP. Supports settings like `http` (proxy configuration), `telemetry`, and `github-enterprise` (enterprise URI)."
        ),
    ] = UNSET


class PythonLanguageServerConfig(Config, kw_only=True):
    """Configuration options for Python Language Server.

    pylsp handles completion, hover, go-to-definition, and diagnostics."""

    enabled: Annotated[
        bool, Meta(description="Enable this language server.")
    ] = False
    enable_mypy: Annotated[
        bool, Meta(description="Enable mypy diagnostics in pylsp.")
    ] = True
    enable_ruff: Annotated[
        bool, Meta(description="Enable ruff diagnostics in pylsp.")
    ] = True
    enable_flake8: Annotated[
        bool, Meta(description="Enable flake8 diagnostics in pylsp.")
    ] = False
    enable_pydocstyle: Annotated[
        bool, Meta(description="Enable pydocstyle diagnostics in pylsp.")
    ] = False
    enable_pylint: Annotated[
        bool, Meta(description="Enable pylint diagnostics in pylsp.")
    ] = False
    enable_pyflakes: Annotated[
        bool, Meta(description="Enable pyflakes diagnostics in pylsp.")
    ] = False


class BasedpyrightServerConfig(Config, kw_only=True):
    """Configuration options for basedpyright Language Server.

    basedpyright handles completion, hover, go-to-definition, and diagnostics,
    but we only use it for diagnostics."""

    enabled: Annotated[
        bool | UnsetType, Meta(description="Enable this language server.")
    ] = UNSET


class TyLanguageServerConfig(Config, kw_only=True):
    """Configuration options for Ty Language Server.

    ty handles completion, hover, go-to-definition, and diagnostics,
    but we only use it for diagnostics."""

    enabled: Annotated[
        bool | UnsetType, Meta(description="Enable this language server.")
    ] = UNSET


class PyreflyLanguageServerConfig(Config, kw_only=True):
    """Configuration options for Pyrefly Language Server.

    Pyrefly handles completion, hover, go-to-definition, and diagnostics."""

    enabled: Annotated[
        bool | UnsetType, Meta(description="Enable this language server.")
    ] = UNSET


class LanguageServersConfig(Config, kw_only=True):
    """Configuration options for language servers."""

    pylsp: Annotated[
        PythonLanguageServerConfig, Meta(description="the pylsp config")
    ] = field(default_factory=PythonLanguageServerConfig)
    basedpyright: Annotated[
        BasedpyrightServerConfig | UnsetType,
        Meta(description="the basedpyright config"),
    ] = UNSET
    ty: Annotated[
        TyLanguageServerConfig | UnsetType, Meta(description="the ty config")
    ] = UNSET
    pyrefly: Annotated[
        PyreflyLanguageServerConfig | UnsetType,
        Meta(description="the pyrefly config"),
    ] = UNSET


class DiagnosticsConfig(Config, kw_only=True):
    """Configuration options for diagnostics."""

    enabled: Annotated[
        bool | UnsetType,
        Meta(description="if `True`, diagnostics will be shown in the editor"),
    ] = UNSET
    sql_linter: Annotated[
        bool,
        Meta(description="if `True`, SQL cells will have linting enabled"),
    ] = True


class LintConfig(Config, kw_only=True):
    """Configuration for lint rule selection.

    Follows ruff-inspired semantics for selecting which rules to run
    during `marimo check`."""

    select: Annotated[
        list[str],
        Meta(
            description='list of rule code prefixes that replaces the default enabled set. Use `"ALL"` to select all rules. Example: `["MB", "MR001"]`'
        ),
    ] = field(default_factory=list)
    ignore: Annotated[
        list[str],
        Meta(
            description="list of rule code prefixes to remove from the enabled set."
        ),
    ] = field(default_factory=list)


class SnippetsConfig(Config, kw_only=True):
    """Configuration for snippets."""

    custom_paths: Annotated[
        list[str],
        Meta(description="Paths to directories containing custom snippets."),
    ] = field(default_factory=list)
    include_default_snippets: Annotated[
        bool, Meta(description="Include the built-in snippets.")
    ] = True


class DatasourcesConfig(Config, kw_only=True):
    """Configuration for datasources panel."""

    auto_discover_schemas: Annotated[
        bool | Literal["auto"] | UnsetType,
        Meta(description="if `True`, include schemas in the datasource"),
    ] = UNSET
    auto_discover_tables: Annotated[
        bool | Literal["auto"] | UnsetType,
        Meta(description="if `True`, include tables in the datasource"),
    ] = UNSET
    auto_discover_columns: Annotated[
        bool | Literal["auto"] | UnsetType,
        Meta(
            description="if `True`, include columns & table metadata in the datasource"
        ),
    ] = UNSET


class FolderConfig(Config, kw_only=True):
    """Configuration for an additional file browser root."""

    path: Annotated[str, Meta(description="the absolute path to the folder")]
    name: Annotated[
        str | None,
        Meta(description="an optional display name for the folder"),
    ] = None


class FileBrowserConfig(Config, kw_only=True):
    """Configuration for the file browser panel."""

    folders: Annotated[
        list[FolderConfig],
        Meta(
            description="additional absolute folders to show in the file browser"
        ),
    ] = field(default_factory=list)


class SharingConfig(Config, kw_only=True):
    """Configuration for sharing features."""

    html: Annotated[
        bool | UnsetType,
        Meta(
            description="if `False`, HTML sharing options will be hidden from the UI"
        ),
    ] = UNSET
    wasm: Annotated[
        bool | UnsetType,
        Meta(
            description="if `False`, WebAssembly sharing options will be hidden from the UI"
        ),
    ] = UNSET
    molab: Annotated[
        bool | UnsetType,
        Meta(
            description="if `False`, molab sharing options will be hidden from the UI"
        ),
    ] = UNSET


class StoreConfig(Config, kw_only=True):
    """Configuration for a single cache store."""

    type: Annotated[
        StoreKey | str,
        Meta(description="Cache store backend or installed entry-point name."),
    ] = "file"
    args: Annotated[
        dict[str, Any],
        Meta(
            description="Keyword arguments passed to the cache store constructor.",
            extra={"sensitive": True},
        ),
    ] = field(default_factory=dict)


CacheStoreConfig = list[StoreConfig] | StoreConfig


class CacheConfig(Config, kw_only=True):
    """Configuration for caching."""

    verification: Annotated[
        CacheVerification,
        Meta(
            description="Cache signature verification posture: off, on, or strict."
        ),
    ] = "off"
    store: Annotated[
        CacheStoreConfig | None,
        Meta(
            description="Backing cache store, or a list of stores composed into a tiered store."
        ),
    ] = None
    loader: Annotated[
        CacheLoader,
        Meta(description="Default loader for mo.persistent_cache."),
    ] = "lazy"


class SigningConfig(Config, kw_only=True):
    """Cache-signing trust and identity."""

    trusted_signers: Annotated[
        dict[str, str],
        Meta(
            description="Trusted key fingerprints (SHA256:<base64>) mapped to advisory labels. Trust permits code execution when restoring cached Python objects."
        ),
    ] = field(default_factory=dict)
    private_key_path: Annotated[
        str | None,
        Meta(
            description="Absolute path to this machine's private signing key. Not exposed to the frontend.",
            extra={"sensitive": True},
        ),
    ] = None


class ExperimentalConfig(Config, kw_only=True):
    """Configuration for experimental features.

    Features exposed on the frontend must match the frontend config."""

    markdown: Annotated[
        bool | UnsetType,
        Meta(description="Enable experimental Markdown notebook features."),
    ] = UNSET
    wasm_layouts: Annotated[
        bool | UnsetType,
        Meta(
            description="Enable experimental layouts in WebAssembly notebooks."
        ),
    ] = UNSET
    external_agents: Annotated[
        bool | UnsetType,
        Meta(
            description="Deprecated; prefer marimo pair. Enable external agents such as Claude Code and Codex.",
            extra={"deprecated": True},
            extra_json_schema={"deprecated": True},
        ),
    ] = UNSET
    isolate_apps: Annotated[
        bool,
        Meta(description="Run applications in separate processes."),
    ] = False
    debugger: Annotated[
        bool,
        Meta(
            description="Enable live debugging with gutter breakpoints and pdb."
        ),
    ] = False
    line_timing: Annotated[
        bool,
        Meta(
            description="Highlight the active line and show per-line execution timing."
        ),
    ] = False
    execution_type: Annotated[
        ExecutionType,
        Meta(
            description="Experimental cell declaration handling: relaxed or strict."
        ),
    ] = "relaxed"


class MCPServerStdioConfig(
    Config, kw_only=True, tag="stdio", tag_field="__marimo_transport__"
):
    """Configuration for STDIO transport MCP servers"""

    command: Annotated[
        str, Meta(description="Command used to launch the MCP server.")
    ]
    args: Annotated[
        list[str] | UnsetType | None,
        Meta(description="Arguments passed to the MCP server command."),
    ] = UNSET
    env: Annotated[
        dict[str, str] | UnsetType | None,
        Meta(
            description="Environment variables supplied to the MCP server.",
            extra={"sensitive": True},
        ),
    ] = UNSET
    disabled: Annotated[
        bool | UnsetType | None, Meta(description="Disable this MCP server.")
    ] = UNSET


class MCPServerStreamableHttpConfig(
    Config, kw_only=True, tag="http", tag_field="__marimo_transport__"
):
    """Configuration for Streamable HTTP transport MCP servers"""

    url: Annotated[
        str, Meta(description="URL of the streamable HTTP MCP server.")
    ]
    headers: Annotated[
        dict[str, str] | UnsetType | None,
        Meta(
            description="HTTP headers sent to the MCP server.",
            extra={"sensitive": True},
        ),
    ] = UNSET
    timeout: Annotated[
        float | UnsetType | None,
        Meta(description="Timeout in seconds for MCP server requests."),
    ] = UNSET
    env: Annotated[
        dict[str, str] | UnsetType | None,
        Meta(
            description="Environment variables used by the MCP server configuration.",
            extra={"sensitive": True},
        ),
    ] = UNSET
    disabled: Annotated[
        bool | UnsetType | None, Meta(description="Disable this MCP server.")
    ] = UNSET


MCPServerConfig = MCPServerStdioConfig | MCPServerStreamableHttpConfig


class MCPConfig(Config, kw_only=True):
    """Configuration for MCP servers

    Note: the field name `mcpServers` is camelCased to match MCP server
    config conventions used by popular AI applications (e.g. Cursor, Claude Desktop, etc.)"""

    mcpServers: Annotated[
        dict[str, MCPServerConfig],
        Meta(description="Named MCP server configurations."),
    ] = field(default_factory=dict)
    presets: Annotated[
        list[Literal["marimo", "context7"]],
        Meta(description="Built-in MCP server presets to enable."),
    ] = field(default_factory=list)
    _mcp_path = ()


class MarimoConfig(Config, kw_only=True):
    """Configuration for the marimo editor"""

    completion: Annotated[
        CompletionConfig,
        Meta(description="Configuration for code completion."),
    ] = field(default_factory=CompletionConfig)
    display: Annotated[
        DisplayConfig, Meta(description="Configuration for display.")
    ] = field(default_factory=DisplayConfig)
    formatting: Annotated[
        FormattingConfig,
        Meta(description="Configuration for code formatting."),
    ] = field(default_factory=FormattingConfig)
    keymap: Annotated[
        KeymapConfig, Meta(description="Configuration for keymaps.")
    ] = field(default_factory=KeymapConfig)
    runtime: Annotated[
        RuntimeConfig, Meta(description="Configuration for runtime.")
    ] = field(default_factory=RuntimeConfig)
    save: Annotated[
        SaveConfig, Meta(description="Configuration for saving.")
    ] = field(default_factory=SaveConfig)
    server: Annotated[
        ServerConfig, Meta(description="Configuration for the server.")
    ] = field(default_factory=ServerConfig)
    package_management: Annotated[
        PackageManagementConfig,
        Meta(description="Configuration options for package management."),
    ] = field(default_factory=PackageManagementConfig)
    ai: Annotated[
        AiConfig, Meta(description="Configuration options for AI.")
    ] = field(default_factory=AiConfig)
    language_servers: Annotated[
        LanguageServersConfig,
        Meta(description="Configuration options for language servers."),
    ] = field(default_factory=LanguageServersConfig)
    diagnostics: Annotated[
        DiagnosticsConfig,
        Meta(description="Configuration options for diagnostics."),
    ] = field(default_factory=DiagnosticsConfig)
    lint: Annotated[
        LintConfig,
        Meta(description="Configuration for lint rule selection."),
    ] = field(default_factory=LintConfig)
    experimental: Annotated[
        ExperimentalConfig,
        Meta(description="Configuration for experimental features."),
    ] = field(default_factory=ExperimentalConfig)
    snippets: Annotated[
        SnippetsConfig, Meta(description="Configuration for snippets.")
    ] = field(default_factory=SnippetsConfig)
    datasources: Annotated[
        DatasourcesConfig,
        Meta(description="Configuration for datasources panel."),
    ] = field(default_factory=DatasourcesConfig)
    file_browser: Annotated[
        FileBrowserConfig | None,
        Meta(description="Configuration for the file browser panel."),
    ] = None
    sharing: Annotated[
        SharingConfig | None,
        Meta(description="Configuration for sharing features."),
    ] = None
    mcp: Annotated[
        MCPConfig, Meta(description="Configuration for MCP servers")
    ] = field(default_factory=MCPConfig)
    venv: Annotated[
        VenvConfig,
        Meta(
            description="Configuration for an external Python environment in edit mode."
        ),
    ] = field(default_factory=VenvConfig)
    cache: Annotated[
        CacheConfig, Meta(description="Configuration for caching.")
    ] = field(default_factory=CacheConfig)
    signing: Annotated[
        SigningConfig,
        Meta(description="Cache-signing trust and identity."),
    ] = field(default_factory=SigningConfig)
    _mcp_path = ("mcp",)
