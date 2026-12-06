# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from msgspec.structs import replace as structs_replace

from marimo import _loggers
from marimo._ast.app import App, InternalApp
from marimo._ast.app_config import _AppConfig
from marimo._ast.cell import CellConfig
from marimo._ast.cell_id import CellIdGenerator, notebook_cell_ids
from marimo._ast.compiler import ir_cell_factory
from marimo._ast.dedent import fixed_dedent
from marimo._ast.names import (
    DEFAULT_CELL_NAME,
    SETUP_CELL_NAME,
    TOPLEVEL_CELL_PREFIX,
)
from marimo._ast.parse import (
    MarimoFileError,
    NonMarimoPythonScriptError,
    all_violations_soft,
    is_non_marimo_markdown,
    is_non_marimo_python_script,
)
from marimo._messaging.notebook.document import NotebookCell
from marimo._schemas.serialization import (
    CellDef,
    ClassCell,
    FunctionCell,
    NotebookSerialization,
    SetupCell,
    UnparsableCell,
)
from marimo._session.notebook.serializer import get_notebook_serializer
from marimo._types.ids import CellId_t
from marimo._utils.marimo_path import MarimoPath

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._ast.cell_manager import CellManager

LOGGER = _loggers.marimo_logger()

# Notebooks have 4 entry points:
# 1. edit mode
# 2. run mode
# 3. as a script
# 4. loaded as a module
#
# When being run as a script or module, the expectation is to run _as_ python.
# However for "managed" marimo (i.e. run/ edit), the expectation is to not fail
# on startup and defer errors to the runtime.


@dataclass
class LoadResult:
    """Result of attempting to load a marimo notebook.

    status can be one of:
     - empty: No content, or only comments / a doc string
     - has_warnings: Parsed, but has soft issues auto-corrected on save
     - has_errors: Parsed, but has errors that may lose data on save (**can load!!**)
     - invalid: Could not be parsed as a marimo notebook (**cannot load**)
     - valid: Parsed and valid marimo notebook
    """

    status: Literal[
        "empty", "has_warnings", "has_errors", "invalid", "valid"
    ] = "empty"
    notebook: NotebookSerialization | None = None
    contents: str | None = None


def _maybe_contents(filename: str | Path | None) -> str | None:
    if filename is None:
        return None

    return Path(filename).read_text(encoding="utf-8", errors="replace").strip()


def find_cell(filename: str, lineno: int) -> CellDef | None:
    """Find the cell at the given line number in the notebook.

    Args:
        filename: Path to a marimo notebook file (.py or .md)
        lineno: Line number to search for
    """
    load_result = get_notebook_status(filename)
    if load_result.notebook is None:
        raise OSError("Could not resolve notebook.")
    previous = None
    for cell in load_result.notebook.cells:
        if cell.lineno > lineno:
            break
        previous = cell
    return previous


def app_options(
    notebook: NotebookSerialization, filepath: str | None = None
) -> dict[str, Any]:
    """The options the notebook's file passes to its app."""
    filepath = filepath or notebook.filename
    # Markdown frontmatter may contain non-config metadata (e.g., author,
    # description). Filter to only pass recognized config keys to App().
    if filepath and MarimoPath(filepath).is_markdown():
        return _AppConfig.sanitize(notebook.app.options)
    return notebook.app.options


def source_cells(
    notebook: NotebookSerialization, ids: CellIdGenerator | None = None
) -> list[NotebookCell]:
    """The notebook's cells as a loaded app holds them, without compiling.

    One cell per cell of `notebook`, in order. `ids` mints the cell ids.
    Without it they are the ids of an app loaded from the notebook.
    """
    ids = ids or notebook_cell_ids()
    setup_id = CellId_t(ids.prefix + SETUP_CELL_NAME)
    cells: list[NotebookCell] = []
    for cell in notebook.cells:
        if isinstance(cell, UnparsableCell):
            options = dict(cell.options)
            name = options.pop("name", None)
            # An unparsable first cell named setup is the setup cell.
            is_setup = not cells and name == SETUP_CELL_NAME
            cells.append(
                NotebookCell(
                    id=setup_id if is_setup else ids.create_cell_id(),
                    code=fixed_dedent(cell.code).strip(),
                    name=name or DEFAULT_CELL_NAME,
                    config=CellConfig.from_dict(options),
                )
            )
            continue
        toplevel = isinstance(cell, (FunctionCell, ClassCell))
        cells.append(
            NotebookCell(
                id=setup_id
                if isinstance(cell, SetupCell)
                else ids.create_cell_id(),
                code=cell.code,
                name=f"{TOPLEVEL_CELL_PREFIX}{cell.name}"
                if toplevel
                else cell.name,
                config=CellConfig.from_dict(cell.options),
            )
        )
    return cells


def _registered_code(cell_def: CellDef, cell: NotebookCell) -> str:
    """The code that registering `cell` gives its document entry."""
    # Compiling replaces non-breaking spaces, unless the cell fails to compile.
    if isinstance(cell_def, UnparsableCell) or "\u00a0" not in cell.code:
        return cell.code
    try:
        return ir_cell_factory(cell_def, cell_id=cell.id)._cell.code
    except SyntaxError:
        return cell.code


def _registered_codes(
    notebook: NotebookSerialization, cells: list[NotebookCell]
) -> Iterator[tuple[CellId_t, str]]:
    for cell_def, cell in zip(notebook.cells, cells, strict=True):
        yield cell.id, _registered_code(cell_def, cell)


def notebook_code(notebook: NotebookSerialization) -> str:
    """Concatenate cell code in the same order and form as a loaded app."""
    return "".join(
        code for _, code in _registered_codes(notebook, source_cells(notebook))
    )


def load_notebook_ir(
    notebook: NotebookSerialization,
    filepath: str | None = None,
    previous: CellManager | None = None,
) -> App:
    """Load a notebook IR into an App.

    With `previous`, cells take the ids of the `previous` cells they match,
    and reuse their compiled cells when the code is unchanged.
    """
    # Use filepath from notebook if not explicitly provided
    if filepath is None:
        filepath = notebook.filename

    app = App(**app_options(notebook, filepath), _filename=filepath)
    manager = app._cell_manager
    cells = source_cells(notebook, manager._cell_id_generator)
    if previous is not None and cells:
        codes = dict(_registered_codes(notebook, cells))
        cells = [
            structs_replace(cell, id=cell_id)
            for cell, cell_id in zip(
                cells, manager.match_ids(previous, codes), strict=True
            )
        ]
    with manager.batch_registration():
        for cell_def, cell in zip(notebook.cells, cells, strict=True):
            if isinstance(cell_def, UnparsableCell):
                app._unparsable_source(cell_def.code, cell)
                continue
            manager.register_ir_cell(
                cell_def, cell, InternalApp(app), previous
            )
    if notebook.header and notebook.header.value:
        app._header = notebook.header.value
    return app


def get_notebook_status(filename: str) -> LoadResult:
    """Attempts to parse an app- should raise SyntaxError on failure.

    Args:
        filename: Path to a marimo notebook file (.py or .md)

    Returns:
        True if a falid code path.

    Raises:
        SyntaxError: If the file contains a syntax error
    """
    path = Path(filename)

    contents = _maybe_contents(filename)
    if not contents:
        return LoadResult(status="empty", contents=contents)

    # NB. Slurm executes sbatch scripts from a spooled copy of the submitted
    # file, which has no extension — fall back to the Python serializer.
    handler = get_notebook_serializer(path, contents, default=".py")
    notebook = handler.deserialize(contents, filepath=filename)

    # NB. A invalid notebook can still be opened.
    if not notebook.valid:
        if is_non_marimo_python_script(notebook):
            return LoadResult(
                status="invalid", notebook=notebook, contents=contents
            )
        # Only comments or a doc string — treat as empty per status definition
        return LoadResult(status="empty", notebook=notebook, contents=contents)
    # Plain markdown (no marimo cells/metadata) parses into a "valid" notebook
    # of markdown cells, but is not a marimo notebook — flag it as invalid so
    # the linter leaves it untouched. NB. it can still be opened/bootstrapped.
    if is_non_marimo_markdown(notebook):
        return LoadResult(
            status="invalid", notebook=notebook, contents=contents
        )
    if len(notebook.violations) > 0:
        LOGGER.debug(
            "Notebook has violations: \n%s",
            "\n".join(map(repr, notebook.violations)),
        )
        if all_violations_soft(notebook.violations):
            return LoadResult(
                status="has_warnings", notebook=notebook, contents=contents
            )
        return LoadResult(
            status="has_errors", notebook=notebook, contents=contents
        )
    return LoadResult(status="valid", notebook=notebook, contents=contents)


FAILED_LOAD_NOTEBOOK_MESSAGE = (
    "Static loading of notebook failed. "
    "Please report this issue to the marimo team and include your notebook if possible — "
    "https://github.com/marimo-team/marimo/issues/new?template=bug_report.yaml"
)


def read_notebook(filename: str | Path | None) -> NotebookSerialization | None:
    """Parse a notebook file without building its app.

    Args:
        filename: Path to a marimo notebook file (.py or .md)

    Returns:
        The parsed notebook, or `None` if the file is empty, contains only
        comments, or is not a valid marimo notebook.

    Raises:
        MarimoFileError: If the file exists but doesn't define a valid marimo app
        NonMarimoPythonScriptError: If the file is a Python script
        SyntaxError: If the file contains a syntax error
        FileNotFoundError: If the file doesn't exist
    """
    if filename is None:
        return None

    path = Path(filename)
    handler = get_notebook_serializer(path)

    contents = _maybe_contents(filename)
    if not contents:
        return None

    try:
        notebook_ir = handler.deserialize(contents, filepath=str(path))
    except MarimoFileError as e:
        LOGGER.error(FAILED_LOAD_NOTEBOOK_MESSAGE)
        raise MarimoFileError(FAILED_LOAD_NOTEBOOK_MESSAGE) from e
    if notebook_ir and is_non_marimo_python_script(notebook_ir):
        # Should fail instead of overriding contents
        raise NonMarimoPythonScriptError(
            f"Python script {path} is not a marimo notebook."
        )

    if not notebook_ir.valid:
        LOGGER.error(f"Notebook {path} is not a valid marimo notebook.")
        return None
    return notebook_ir


def load_app(
    filename: str | Path | None, previous: CellManager | None = None
) -> App | None:
    """Load and return app from a marimo-generated module.

    Args:
        filename: Path to a marimo notebook file (.py or .md)
        previous: Cell manager of an earlier load of the notebook. Cells
            take the ids of the cells they match in it, and reuse its
            compiled cells when the code is unchanged.

    Returns:
        The marimo App instance if the file exists and contains valid code,
        None if the file is empty or contains only comments.

    Raises:
        MarimoFileError: If the file exists but doesn't define a valid marimo app
        RuntimeError: If there are issues loading the module
        SyntaxError: If the file contains a syntax error
        FileNotFoundError: If the file doesn't exist
    """
    notebook_ir = read_notebook(filename)
    if notebook_ir is None:
        return None
    try:
        app = load_notebook_ir(notebook_ir, previous=previous)
        app._cell_manager.ensure_one_cell(previous)
        return app
    except MarimoFileError as e:
        LOGGER.error(FAILED_LOAD_NOTEBOOK_MESSAGE)
        raise MarimoFileError(FAILED_LOAD_NOTEBOOK_MESSAGE) from e
