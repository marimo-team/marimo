# Copyright 2026 Marimo. All rights reserved.
"""Write notebook sources to a file, remembering what was written."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeAlias

from marimo import _loggers
from marimo._ast.names import DEFAULT_CELL_NAME
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._environments import script_metadata
from marimo._environments.script_metadata import (
    notebook_file_lock,
    with_python_version_requirement,
)
from marimo._schemas.serialization import (
    AppInstantiation,
    CellDef,
    Header,
    NotebookSerializationV1,
)
from marimo._session.notebook.serializer import get_notebook_serializer
from marimo._session.notebook.storage import (
    FilesystemStorage,
    StorageInterface,
)
from marimo._utils.generated_with import (
    contents_differ_excluding_generated_with,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from marimo._ast.type_inference import TypeInferenceMode
    from marimo._messaging.notebook.document import NotebookCell

LOGGER = _loggers.marimo_logger()

NotebookConfigTransform: TypeAlias = Callable[
    [str, dict[str, Any]], tuple[str, dict[str, Any]]
]


def cells_to_ir(
    cells: Iterable[NotebookCell],
    app_config: Mapping[str, Any],
    *,
    header: str | None = None,
) -> NotebookSerializationV1:
    """The serialization of these cells, app options, and loaded header.

    The writer prefers the current file's header and sets the filename.
    """
    return NotebookSerializationV1(
        header=Header(value=header) if header else None,
        app=AppInstantiation(options=dict(app_config)),
        cells=[
            CellDef(
                code=cell.code,
                name=cell.name or DEFAULT_CELL_NAME,
                options=cell.config.asdict(),
            )
            for cell in cells
        ],
    )


class NotebookWriter:
    """Serializes notebook IR to a file and remembers the text last written.

    Share one writer between everything that writes a notebook file, so a
    watcher can tell the notebook's own writes from someone else's, and a
    write whose text is already on disk is skipped.
    """

    def __init__(self, storage: StorageInterface | None = None) -> None:
        self.storage: StorageInterface = storage or FilesystemStorage()
        # Reentrant so a caller can wrap several writes in one critical
        # section while each write re-acquires for direct callers.
        self.lock = threading.RLock()
        self.last_content: str | None = None
        self.last_header: str | None = None

    def write_ir(
        self,
        path: Path,
        *,
        notebook: NotebookSerializationV1 | None,
        persist: bool,
        previous_path: Path | None = None,
        infer_types: TypeInferenceMode = "off",
        line_length: int = 79,
        config_patch: dict[str, Any] | None = None,
        config_transform: NotebookConfigTransform | None = None,
    ) -> str:
        """Serialize `notebook` for `path` and, if `persist`, write it.

        If `notebook` is None, read its cells and options under the file lock.
        The file's header is kept, read from `previous_path` when the file
        is being renamed. Returns the text written, or the text already on
        disk when the serialization matches the last write.
        """
        LOGGER.debug("Saving notebook to %s", path)

        # Read the header and write the cells under the same lock as manifest
        # edits, so neither writer can restore the other's stale contents.
        file_lock = notebook_file_lock(str(path)) if persist else nullcontext()
        with self.lock, file_lock:
            # Get the header in case it was modified by the user (e.g. package installation)
            handler = get_notebook_serializer(path)
            if notebook is None:
                notebook = handler.deserialize(
                    self.storage.read(path), str(path)
                )
            header: str | None = None
            if previous_path and previous_path.exists():
                header = handler.extract_header(previous_path)
            elif path.exists():
                header = handler.extract_header(path)

            if header is None and notebook.header is not None:
                header = notebook.header.value

            if path.suffix == ".py" and GLOBAL_SETTINGS.MANAGE_SCRIPT_METADATA:
                from marimo._ast.codegen import _extract_header_comments

                header = _extract_header_comments(
                    replace(notebook, header=Header(value=header or ""))
                )
                if (
                    script_metadata.loads(header or "", block_type="script")
                    is None
                ):
                    project = with_python_version_requirement(
                        {"dependencies": ["marimo"]}
                    )
                    header = script_metadata.prepend_block(
                        header or "", script_metadata.dumps(project)
                    )

            if config_patch:
                from marimo._config.notebook import update_config_header

                header = update_config_header(
                    header or "",
                    config_patch,
                    markdown=path.suffix in (".md", ".qmd"),
                )

            app = notebook.app
            if config_transform is not None:
                header, options = config_transform(
                    header or "", dict(app.options)
                )
                app = AppInstantiation(options=options)

            # Rewrap with header if relevant and set filename.
            notebook = NotebookSerializationV1(
                app=app,
                header=Header(value=header) if header else notebook.header,
                cells=notebook.cells,
                violations=notebook.violations,
                valid=notebook.valid,
                filename=str(path),
            )
            contents = handler.serialize(
                notebook, infer_types=infer_types, line_length=line_length
            )

            self.last_header = header
            if persist:
                if self.content_matches_last_save(contents):
                    return self.last_content or contents
                self.storage.write(path, contents)
                self.remember(contents)

            return contents

    def remember(self, content: str) -> None:
        """Record `content` as what is on disk, after a write or a reload."""
        with self.lock:
            self.last_content = content.strip()

    def content_matches_last_save(self, content: str) -> bool:
        """Whether `content` is what this writer last wrote or reloaded.

        Differences in the `__generated_with` version alone do not count.
        """
        with self.lock:
            baseline = self.last_content
            if baseline is None:
                return False
            if content.strip() == baseline:
                return True
            return not contents_differ_excluding_generated_with(
                content, baseline
            )
