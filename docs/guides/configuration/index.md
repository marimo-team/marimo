# Configuration
marimo’s editor, runtime, and server can be configured through user settings, project files, notebook metadata, and environment variables. This page explains how to find available options, set their values, and determine which source takes priority.

## Configuration options

Browse the [configuration reference](../../api/configuration.md) for all options,
including their types, defaults, and allowed values.

For available options, descriptions, types, and defaults, run:

```bash
marimo config describe
```

For guidance on specific configuration options, see [runtime configuration](runtime_configuration.md),
[AI assistance](../editor_features/ai_completion.md), and
[theming](theming.md).

To view the configuration values being used:

```bash
marimo config show
```

Pass a notebook path to include its script metadata:

```bash
marimo config show notebook.py
```


## Ways to set configurations

marimo applies each configuration value individually from the configuration sources listed below.

The configuration sources are listed below **in order, from lowest to highest priority**.

1. <a id="user-configuration-file"></a><a id="user-settings"></a>**User configuration**

    The **User settings** UI edits the **first existing file** in this search order:

    1. `$XDG_CONFIG_HOME/marimo/marimo.toml`, defaulting to
       `~/.config/marimo/marimo.toml`
    2. `~/.marimo.toml` (legacy support)

    If neither exists, marimo creates its user configuration file at the XDG location.
    You can also edit the TOML file directly:

    ```toml title="marimo.toml"
    [display]
    theme = "dark"
    ```

2. <a id="overriding-settings-with-pyprojecttoml"></a>**Project configuration**

    Starting at the current working directory, marimo searches upward to the
    filesystem root for `marimo.toml` or a `pyproject.toml` containing a
    `[tool.marimo]` table. It uses the first matching directory, preferring
    `marimo.toml` if both files are present. Only one project file is loaded;
    settings from ancestor project files are not merged.

    Pyprojects without marimo configuration are skipped. An empty `[tool.marimo]`
    table counts as a match. The search starts at the working directory even when
    the notebook is elsewhere.

    Use plain sections in `marimo.toml`:

    ```toml title="marimo.toml"
    [display]
    theme = "dark"
    ```

    Or use `[tool.marimo]` sections in `pyproject.toml`:

    ```toml title="pyproject.toml"
    [tool.marimo.display]
    theme = "dark"
    ```

    Paths in `runtime.pythonpath`, `runtime.dotenv`, `display.custom_css`, and
    `keymap.vimrc` are resolved relative to the selected configuration file.
    Workspace `.marimo.toml` files are no longer discovered;
    rename them to `marimo.toml` to use them as project configuration.
    `~/.marimo.toml` remains supported as legacy user configuration.

    For a file-browser configuration example, see [additional file browser roots](../editor_features/panels.md#additional-file-browser-roots).

3. <a id="script-metadata-configuration"></a>**Script metadata configuration in notebook**

    Put configuration in a [PEP 723](https://peps.python.org/pep-0723/) script block
    at the top of a notebook to override project and user settings for that notebook:

    ```python
    # /// script
    # [tool.marimo.display]
    # theme = "dark"
    # ///
    ```

    Changes require a server restart. Script metadata supports a subset of options:
    settings that access credentials or external services, such as the `ai`, `mcp`,
    `completion`, `secrets`, and `server` sections, are ignored. It also ignores
    `runtime.auto_instantiate`, `experimental.isolate_apps`, and `display.custom_css`.

4. <a id="environment-variables"></a>**Environment variables**

    Environment variables are named following the pattern `MARIMO_<CATEGORY>_<NAME>`:

    ```bash
    export MARIMO_DISPLAY_THEME=dark
    export MARIMO_RUNTIME_PYTHONPATH='["src", "lib"]'
    export MARIMO_KEYMAP_OVERRIDES='{"run-cell": "Shift-Enter"}'
    ```

    <a id="dotenv-files"></a>
    **Dotenv files** supply environment variables to notebook code when the
    runtime starts, after startup configuration has been resolved. They do not
    form another layer in this hierarchy. Existing environment variables take
    precedence over values in these files.

    By default, marimo loads `.env` beside the nearest `pyproject.toml`, or beside
    the notebook when there is no project. Automatic discovery skips the home
    directory unless it contains the project's `pyproject.toml`. Set
    `runtime.dotenv` to choose different files; see
    [dotenv loading](runtime_configuration.md#env-files) for examples and run
    `marimo config describe` for path resolution rules.

5. **CLI configuration overrides**

    You can use the CLI `--config category.name=value` option with `marimo edit`,
    `marimo run`, or `marimo new` to override settings without saving them:

    ```bash
    marimo edit notebook.py --config display.theme=dark --config runtime.auto_instantiate=true
    ```

To identify which source was used to set each config value, use:
```bash
marimo config show --show-sources
```

### Restrictions and overrides

CLI flags such as `--skip-update-check` take precedence over the corresponding
environment variable. Administrator restrictions such as `MARIMO_RESTRICT_SHARING` are always
enforced, regardless of other sources.

Settings supplied by project files, script metadata, environment variables, or CLI overrides
cannot be overridden through the editor's User settings menu.

!!! note "Trusted configuration"
    `signing`, `cache.verification`, `cache.loader`, `server.session_secret`,
    `server.token_password`, and `server.token_password_file`
    are read only from trusted user configuration (`~/.marimo.toml` or the XDG
    file), environment variables, or explicit CLI overrides. They are ignored in project files, script
    metadata. See [project file security](../../security.md#project-files)
    and [cache signing and trust](../../api/caching.md#cache-signing-and-trust).

For authenticated cross-site embeds, see [cross-site session cookies](../deploying/authentication.md#cross-site-session-cookies).

## Notebook settings

Some notebook-specific settings, such as title, width, [custom CSS](theming.md),
[HTML head](html_head.md), and automatic exports, are managed separately from the rest of marimo's configuration. These notebook-specific settings are stored in the notebook's `marimo.App(...)` Open the notebook menu (⚙️) in the top-right corner of the marimo editor to change them.
