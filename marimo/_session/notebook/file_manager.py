# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from marimo import _loggers
from marimo._ast import load
from marimo._ast.app import App, InternalApp
from marimo._ast.app_config import _AppConfig, overloads_from_env
from marimo._messaging.notebook.changes import (
    Transaction,
)
from marimo._messaging.notebook.document import NotebookCell
from marimo._runtime.layout.layout import (
    LayoutConfig,
    read_layout_config,
    save_layout_config,
)
from marimo._schemas.serialization import NotebookSerializationV1
from marimo._session.notebook.storage import (
    FilesystemStorage,
    StorageInterface,
)
from marimo._session.notebook.writer import (
    NotebookConfigTransform,
    NotebookWriter,
    cells_to_ir,
)
from marimo._types.ids import CellId_t
from marimo._utils.http import HTTPException, HTTPStatus
from marimo._utils.marimo_path import MarimoPath

LOGGER = _loggers.marimo_logger()

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from marimo._ast.cell_manager import CellManager
    from marimo._ast.type_inference import TypeInferenceMode
    from marimo._config.config_schema import MarimoConfig
    from marimo._config.manager import MarimoConfigManager
    from marimo._config.notebook_store import (
        NotebookConfigStore,
        NotebookMetadata,
    )
    from marimo._server.models.models import (
        CopyNotebookRequest,
    )


def new_app_options() -> dict[str, Any]:
    """The app options of a notebook whose file holds no notebook yet."""
    return overloads_from_env().asdict_difference()


def app_config(notebook: NotebookSerializationV1 | None) -> _AppConfig:
    """The config of the app a file manager loads from `notebook`.

    `None` is a file that holds no notebook yet.
    """
    if notebook is None:
        return _AppConfig.from_untrusted_dict(new_app_options())
    # The loaded app reports the options this config does not know.
    config = _AppConfig.from_untrusted_dict(
        load.app_options(notebook), silent=True
    )
    return config.update(overloads_from_env().asdict_difference())


def canonicalize_filename(filename: str) -> str:
    # If its not a valid Python or Markdown file, then add .py
    if not MarimoPath.is_valid_path(filename):
        filename += ".py"
    return os.path.expanduser(filename)


class AppFileManager:
    """Manages notebook file operations.

    Responsibilities:
    - App lifecycle management (loading, reloading, state tracking)
    - Coordination between storage backends and serialization
    - Configuration and layout management
    """

    def __init__(
        self,
        filename: str | Path | None,
        *,
        storage: StorageInterface | None = None,
        config_manager: MarimoConfigManager | None = None,
    ) -> None:
        self._filename = _maybe_path(filename)

        self.storage: StorageInterface = storage or FilesystemStorage()
        self.writer = NotebookWriter(self.storage)

        from marimo._config.manager import (
            ScriptConfigReader,
            get_default_config_manager,
        )

        base = config_manager or get_default_config_manager(
            current_path=self.path
        )
        self.config_reader = base.with_partial(ScriptConfigReader(self.path))
        self._pending_config: dict[str, Any] = {}

        # Load the app
        self.app, created = self._load_app(self.path)

        # TODO(MO-7927): The host follows the editor's writes through these
        # hooks until the notebook owns persistence and no second writer
        # remains to follow.
        self.on_persisted: (
            Callable[[Sequence[NotebookCell], dict[str, Any]], None] | None
        ) = None
        """Called with the cells and app config a save wrote, on its thread.

        The cells are the snapshot the save was given, not the live
        document, which another thread may have changed meanwhile.
        """
        self.on_config_changed: Callable[[], None] | None = None
        """Called after the app config changes, on the changing thread."""

        # Serializes concurrent writers. Public entry points wrap the full
        # "mutate app + _save_file" sequence and the writer re-acquires.
        self._save_lock = self.writer.lock
        # Foreground writes supersede queued autosaves.
        self._autosave_generation = 0

        from marimo._config.notebook_store import NotebookConfigStore

        self.config_store = NotebookConfigStore(self.path, editor=self)
        self.config_reader = self.config_reader.with_partial(self.config_store)
        if created:
            from marimo._config.notebook import creation_config

            self._pending_config = creation_config(self.notebook_config())

    @property
    def infer_types(self) -> TypeInferenceMode:
        """Read the configured inference backend."""
        if self.config_reader is None:
            return "off"
        formatting = self.config_reader.get_config().formatting
        return formatting.infer_types

    @property
    def line_length(self) -> int:
        """Read the configured annotation line length."""
        if self.config_reader is None:
            return 79
        formatting = self.config_reader.get_config().formatting
        return int(formatting.line_length)

    @property
    def filename(self) -> str | None:
        """Get the current filename as a Path object."""
        return str(self._filename) if self._filename is not None else None

    @filename.setter
    def filename(self, value: str | Path | None) -> None:
        """Set the filename, automatically converting strings to Path objects."""
        self._filename = _maybe_path(value)

    @staticmethod
    def from_app(
        app: InternalApp,
        filename: str | Path | None = None,
    ) -> AppFileManager:
        """Create AppFileManager from an existing InternalApp.

        Args:
            app: The internal app to wrap
            filename: Optional source path for the notebook. When set,
                `AppMetadata.filename` (and therefore `__file__` /
                `mo.notebook_dir()` inside cells) resolves to the source
                file rather than the host process's `__main__`.

        Returns:
            AppFileManager instance
        """
        from marimo._config.manager import get_default_config_manager

        manager = AppFileManager(
            None,
            config_manager=get_default_config_manager(
                current_path=str(filename)
                if filename is not None
                else app.filename
            ),
        )
        # Snapshot to an absolute path at assignment time so a later
        # `chdir` cannot change which file `self.path` resolves to.
        manager.filename = (
            os.path.abspath(str(filename)) if filename is not None else None
        )
        manager.app = app
        manager._pending_config.clear()
        return manager

    def reload(self) -> tuple[Transaction, set[CellId_t]]:
        """Reload the app from storage.

        Splices the existing `CellManager` into the freshly loaded
        `InternalApp` so `app.cell_manager` and
        `app.cell_manager.document` identity is preserved across reload.
        The diff between old and new state is applied to the existing
        document via `apply()`, which advances `_version` monotonically
        and stamps the returned transaction.

        Returns:
            `(transaction, changed_cell_ids)`. `transaction` is
            stamped with the post-apply document version and is suitable
            for broadcasting to consumers. `changed_cell_ids` are the
            ids whose code, name, or config changed, plus all created
            and deleted ids (reorder-only is excluded).
        """
        self._refresh_config()
        current_cell_manager = self.app.cell_manager
        new_app, created = self._load_app(
            self.path, previous=current_cell_manager
        )

        transaction, changed_cell_ids = current_cell_manager.apply_diff_from(
            new_app.cell_manager, source="file-watch"
        )

        # Splice the preserved cell_manager into new_app, then swap the
        # wrapper. App-level fields (_config, _header, _filename,
        # _unparsable) come along automatically — no field enumeration.
        new_app._app._cell_manager = current_cell_manager
        self.app = new_app
        self._pending_config.clear()
        if created:
            from marimo._config.notebook import creation_config

            self._pending_config = creation_config(self.notebook_config())
        self.config_store.changed()

        return transaction, changed_cell_ids

    def reload_and_mark_content_as_last_save(
        self, content: str | None
    ) -> tuple[Transaction, set[CellId_t]]:
        with self._save_lock:
            result = self.reload()
            if content is not None:
                self._mark_content_as_last_save(content)
            return result

    def _is_same_path(self, path: Path) -> bool:
        """Check if the given path is the same as the current filename.

        Args:
            path: Path to compare

        Returns:
            True if paths refer to the same location
        """
        if self._filename is None:
            return False
        return self.storage.is_same_path(self._filename, path)

    def _assert_path_does_not_exist(self, path: Path) -> None:
        """Ensure path doesn't exist, raise HTTPException if it does.

        Args:
            path: Path to check

        Raises:
            HTTPException: If path already exists
        """
        if self.storage.exists(path):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST,
                detail=f"File {path} already exists",
            )

    def _save_file(
        self,
        path: Path,
        *,
        notebook: NotebookSerializationV1,
        persist: bool,
        previous_path: Path | None = None,
        config_transform: NotebookConfigTransform | None = None,
    ) -> str:
        """Save notebook to storage using appropriate format handler.

        All file writes go through this method under `_save_lock`.

        Args:
            path: Target file path
            notebook: Notebook in IR format
            persist: Whether to actually write to storage
            previous_path: Previous file path (for format conversions)
            config_transform: Edit metadata and legacy options under the writer lock.

        Returns:
            Serialized notebook contents
        """
        with self._save_lock:
            had_config_updates = bool(self._pending_config)
            contents = self.writer.write_ir(
                path,
                notebook=notebook,
                persist=persist,
                previous_path=previous_path,
                infer_types=self.infer_types,
                line_length=self.line_length,
                config_patch=self._pending_config,
                config_transform=config_transform,
            )
            if persist:
                self._pending_config.clear()
                self.app._app._header = self.writer.last_header
                if had_config_updates:
                    self._refresh_config()
            # If this is a new unnamed notebook, update the filename
            if self._is_unnamed():
                self._filename = path
            return contents

    def _load_app(
        self, path: str | None, previous: CellManager | None = None
    ) -> tuple[InternalApp, bool]:
        """Load app from storage.

        Args:
            path: Path to load from (None for new notebooks)
            previous: Cell manager whose ids and compiled cells to carry over

        Returns:
            Loaded InternalApp and whether it was newly created
        """
        # Load app using existing loader
        app = load.load_app(path, previous=previous)
        default = overloads_from_env()

        if app is None:
            empty_app = InternalApp(App(**new_app_options()))
            if path is not None and Path(path).is_file():
                from marimo._session.notebook.serializer import (
                    get_notebook_serializer,
                )

                source = get_notebook_serializer(Path(path)).deserialize(
                    self.storage.read(Path(path)), path
                )
                empty_app._app._header = (
                    source.header.value if source.header else None
                )
            empty_app.cell_manager.ensure_one_cell(previous)
            return empty_app, True

        # Manually extend config defaults
        app._config.update(default.asdict_difference())

        result = InternalApp(app)
        # Ensure at least one cell
        result.cell_manager.ensure_one_cell()
        return result, False

    def rename(self, new_filename: str | Path) -> str:
        """Rename the notebook file.

        Args:
            new_filename: New filename (will be canonicalized)

        Returns:
            The filename of the new file.

        Raises:
            HTTPException: If rename fails or target exists
        """
        new_path = Path(canonicalize_filename(str(new_filename)))

        with self._save_lock:
            if self._is_same_path(new_path):
                return new_path.name

            self._assert_path_does_not_exist(new_path)
            self._invalidate_autosaves()

            if self._filename is not None:
                self.storage.rename(self._filename, new_path)
            else:
                # Create new file for unnamed notebooks
                self.storage.write(new_path, "")

            previous_filename = self._filename
            self._filename = new_path
            self.app._app._filename = str(new_path)

            self._save_file(
                new_path,
                notebook=self.app.to_ir(),
                persist=True,
                previous_path=previous_filename,
            )

            return new_path.name

    def read_layout_config(self) -> LayoutConfig | None:
        """Read layout configuration file.

        Returns:
            Layout configuration or None if not configured
        """
        if self.app.config.layout_file is not None and self._filename:
            app_dir = self._filename.parent
            layout = read_layout_config(app_dir, self.app.config.layout_file)
            return layout

        return None

    @property
    def path(self) -> str | None:
        """Get absolute path to notebook file as string.

        Returns:
            Absolute path as string or None if unnamed
        """
        if self._filename is None:
            return None
        return os.path.abspath(str(self._filename))

    def bind_config_store(self, store: NotebookConfigStore) -> None:
        """Attach a shared store to this notebook and its persistence events."""
        store.bind(self)
        self.config_store = store

    def read_metadata(self) -> NotebookMetadata:
        """Snapshot metadata, including settings pending the first save."""
        from marimo._config.notebook import update_config_header
        from marimo._config.notebook_store import NotebookMetadata

        with self._save_lock:
            header = self.app._app._header or ""
            if self._pending_config:
                header = update_config_header(
                    header,
                    self._pending_config,
                    markdown=bool(
                        self._filename
                        and self._filename.suffix in (".md", ".qmd")
                    ),
                )
            return NotebookMetadata(header, self.app.config.explicit_dict())

    def edit_metadata(
        self, transform: Callable[[NotebookMetadata], NotebookMetadata]
    ) -> str:
        """Apply a metadata edit through the notebook's normal save lifecycle."""
        from marimo._config.notebook_store import NotebookMetadata

        with self._save_lock:
            before_content = self.writer.last_content
            if self._filename is not None and before_content is None:
                before_content = self.storage.read(self._filename).strip()
            saved_cells = list(self.app.cell_manager.document.cells)
            removed_options: set[str] = set()
            updated_options: dict[str, Any] = {}

            def apply(
                header: str, options: dict[str, Any]
            ) -> tuple[str, dict[str, Any]]:
                nonlocal removed_options, updated_options
                metadata = transform(NotebookMetadata(header, options))
                removed_options = options.keys() - metadata.options.keys()
                updated_options = metadata.options
                return metadata.header, metadata.options

            if self._filename is None:
                metadata = self.read_metadata()
                header, _ = apply(metadata.header, metadata.options)
                self.app._app._header = header
                self._pending_config.clear()
                content = ""
            else:
                self._invalidate_autosaves()
                content = self._save_file(
                    self._filename,
                    notebook=self.app.to_ir(),
                    persist=True,
                    config_transform=apply,
                )
            defaults = _AppConfig()
            for name in removed_options:
                setattr(self.app.config, name, getattr(defaults, name))
                self.app.config._explicit_fields.discard(name)
            self.app.update_config(updated_options)
            self._refresh_config()
            if self.on_config_changed is not None and (
                before_content is None or content.strip() != before_content
            ):
                self.on_config_changed()
            if self._filename is not None:
                self._persisted(saved_cells)
            return content

    def save_app_config(self, config: dict[str, Any]) -> str:
        """Adapt the existing settings UI to notebook and App persistence."""
        from marimo._config.deprecations import (
            APP_CONFIG_SETTINGS,
            app_config_patch,
        )

        patch = app_config_patch(config)
        app_updates = {
            key: value
            for key, value in config.items()
            if key not in APP_CONFIG_SETTINGS
        }
        if not patch:
            return self._save_app_options(app_updates)
        with self._save_lock:
            self.app.update_config(app_updates)
            self.config_store.save_config(patch)
            return self.config_store.last_content

    def _save_app_options(self, config: dict[str, Any]) -> str:
        with self._save_lock:
            self._update_config(config)
            if self._filename is None:
                return ""
            self._invalidate_autosaves()
            contents = self._save_file(
                self._filename, notebook=self.app.to_ir(), persist=True
            )
            self._persisted(list(self.app.cell_manager.document.cells))
            return contents

    def _refresh_config(self) -> None:
        if self.config_reader is not None:
            from marimo._config.manager import ScriptConfigReader

            for reader in self.config_reader.partials:
                if isinstance(reader, ScriptConfigReader):
                    reader._read_config.cache_clear()

    def notebook_config(self) -> MarimoConfig:
        return self.config_reader.get_config(hide_secrets=False)

    def _update_config(self, config: dict[str, Any]) -> None:
        before = self.app.config.asdict()
        self.app.update_config(config)
        callback = self.on_config_changed
        if callback is not None and self.app.config.asdict() != before:
            callback()

    def save_layout(self, layout: dict[str, Any] | None) -> None:
        """Write the layout file beside the notebook and point the app config
        at it, or clear the config when `layout` is None.

        Raises:
            HTTPException: If the notebook has no file to sit beside.
        """
        with self._save_lock:
            if self._filename is None:
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST,
                    detail="Save the notebook before saving its layout.",
                )
            if layout is None:
                self._update_config({"layout_file": None})
                return
            layout_filename = save_layout_config(
                self._filename.parent,
                self._filename.name,
                LayoutConfig(**layout),
            )
            self._update_config({"layout_file": layout_filename})

    def _persisted(self, cells: Sequence[NotebookCell]) -> None:
        callback = self.on_persisted
        if callback is not None:
            from marimo._config.deprecations import notebook_document_options

            callback(
                cells,
                notebook_document_options(self.app.config.asdict_difference()),
            )

    def capture_autosave_target(self) -> tuple[Path | None, int]:
        with self._save_lock:
            return self._filename, self._autosave_generation

    def save_from_cells(
        self,
        cells: Sequence[NotebookCell],
        *,
        expected_filename: Path | None = None,
        expected_generation: int | None = None,
    ) -> str:
        """Persist a snapshot of document cells with the app's config.

        Used by the server-side auto-save path for `code_mode`
        mutations and by the host. Unlike `save()`, this changes nothing
        in memory: the cells are written as given, and a document that
        has moved on since they were taken keeps its newer state.

        Raises:
            HTTPException: If the notebook is unnamed or the write fails
        """
        if self._filename is None:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST,
                detail="Cannot save an unnamed notebook",
            )

        with self._save_lock:
            if expected_generation is not None:
                if expected_generation != self._autosave_generation:
                    return ""
            if expected_filename is not None:
                if self._filename is None or not self._is_same_path(
                    expected_filename
                ):
                    return ""

            contents = self._save_file(
                self._filename,
                notebook=cells_to_ir(
                    cells,
                    self.app.config.explicit_dict(),
                    header=self.app._app._header,
                ),
                persist=True,
            )
            self._persisted(cells)
            return contents

    def _invalidate_autosaves(self) -> None:
        self._autosave_generation += 1

    def copy(self, request: CopyNotebookRequest) -> str:
        """Copy a notebook file.

        Args:
            request: Copy request with source and destination

        Returns:
            Basename of destination file

        Raises:
            HTTPException: If source doesn't exist, destination exists, or copy fails
        """
        source = Path(request.source)
        destination = Path(request.destination)

        # Validate source exists
        if not self.storage.exists(source):
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST,
                detail=f"Source file {source} does not exist",
            )

        # Check destination doesn't already exist
        self._assert_path_does_not_exist(destination)

        try:
            content = self.storage.read(source)
            self.storage.write(destination, content)
        except HTTPException:
            # Re-raise HTTP exceptions as-is
            raise
        except Exception as err:
            raise HTTPException(
                status_code=HTTPStatus.SERVER_ERROR,
                detail=f"Failed to copy from {source} to {destination}",
            ) from err

        return destination.name

    def to_code(self) -> str:
        """Convert app to Python code without saving.

        Returns:
            Python code representation of the notebook
        """
        from marimo._config.notebook import update_config_header
        from marimo._convert.converters import MarimoConvert
        from marimo._schemas.serialization import Header

        notebook = self.app.to_ir()
        if self._pending_config:
            from dataclasses import replace

            notebook = replace(
                notebook,
                header=Header(
                    value=update_config_header(
                        notebook.header.value if notebook.header else "",
                        self._pending_config,
                        markdown=bool(
                            self._filename
                            and self._filename.suffix in (".md", ".qmd")
                        ),
                    )
                ),
            )
        return MarimoConvert.from_ir(notebook).to_py(
            infer_types=self.infer_types, line_length=self.line_length
        )

    def _is_unnamed(self) -> bool:
        """Check if notebook is unnamed.

        Returns:
            True if filename is None
        """
        return self._filename is None

    @property
    def is_notebook_named(self) -> bool:
        """Check if notebook has a name.

        Returns:
            True if filename is not None
        """
        return self._filename is not None

    def read_file(self) -> str:
        """Read the current file contents from storage.

        Returns:
            File contents as string

        Raises:
            HTTPException: If notebook is unnamed or read fails
        """
        if self._filename is None:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST,
                detail="Cannot read code from an unnamed notebook",
            )
        return self.storage.read(self._filename)

    def _mark_content_as_last_save(self, content: str) -> None:
        self.writer.remember(content)

    def content_matches_last_save(self, content: str) -> bool:
        """Check if the given content matches the last save.

        Used to avoid reloading the file when we detect our own writes.
        Prefer this over `file_content_matches_last_save` when the
        caller already has the file contents in hand.
        """
        return self.writer.content_matches_last_save(content)

    def file_content_matches_last_save(self) -> bool:
        """Check if current file content matches the last save.

        Used to avoid reloading the file when we detect our own writes.
        """
        if self._filename is None or self.writer.last_content is None:
            return False
        try:
            return self.content_matches_last_save(
                self.storage.read(self._filename)
            )
        except Exception as e:
            LOGGER.debug(
                f"Error reading file to check if content matches: {e}"
            )
            return False


def read_css_file(css_file: str, filename: str | None) -> str | None:
    """Read the contents of a CSS file.

    Args:
        css_file: The path to the CSS file. Supports `~` for the home
            directory and relative paths resolved from the notebook directory.
        filename: The filename of the notebook.

    Returns:
        The contents of the CSS file.
    """
    if not css_file:
        return None

    try:
        filepath = Path(css_file).expanduser()
    except RuntimeError as e:
        LOGGER.warning("Failed to resolve custom CSS file %s: %s", css_file, e)
        return None

    # If not an absolute path, make it absolute using the filename
    if not filepath.is_absolute():
        if not filename:
            return None
        filepath = Path(filename).parent / filepath

    if not filepath.exists():
        LOGGER.error("CSS file %s does not exist", filepath)
        return None
    try:
        return filepath.read_text(encoding="utf-8")
    except OSError as e:
        LOGGER.warning(
            "Failed to open custom CSS file %s for reading: %s",
            filepath,
            e,
        )
        return None


def read_html_head_file(
    html_head_file: str, filename: str | None
) -> str | None:
    """Read the contents of an HTML head file.

    Args:
        html_head_file: The path to the HTML head file.
        filename: The filename of the notebook.

    Returns:
        The contents of the HTML head file.
    """
    if not html_head_file or not filename:
        return None

    app_dir = Path(filename).parent
    filepath = app_dir / html_head_file
    if not filepath.exists():
        LOGGER.error("HTML head file %s does not exist", html_head_file)
        return None
    try:
        return filepath.read_text(encoding="utf-8")
    except OSError as e:
        LOGGER.warning(
            "Failed to open HTML head file %s for reading: %s",
            filepath,
            e,
        )
        return None


def _maybe_path(path: str | Path | None) -> Path | None:
    """Convert a string or Path to a Path object."""
    if path is None:
        return None
    if isinstance(path, Path):
        return path
    return Path(path)
