# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from marimo._ast.dedent import split_source_lines

if TYPE_CHECKING:
    from marimo._ast.cell import CellImpl
    from marimo._ast.visitor import Name, VariableData


def _needs_trailing_blank_line(mod: ast.Module, code: str) -> bool:
    """Match Ruff's separator after imports and trailing definitions."""
    if not mod.body:
        return False
    last_stmt = mod.body[-1]
    code_lines = code.rstrip().count("\n") + 1
    if isinstance(last_stmt, (ast.Import, ast.ImportFrom)):
        return last_stmt.end_lineno == code_lines
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.end_lineno == last_stmt.end_lineno
        and all(
            not line.strip()
            or len(line) - len(line.lstrip()) > node.col_offset
            for line in split_source_lines(code)[node.end_lineno :]
        )
        for node in ast.walk(last_stmt)
    )


def _can_strip_bare_return(cell: CellImpl) -> bool:
    """Returns True if a bare return can be safely omitted (ruff-compatible)."""
    # Comment only case
    if not cell.mod.body:
        return False
    # If the user has explicit \n, then we leave it
    if cell.code.rstrip(" \t") != cell.code.rstrip(" \t\r\n"):
        return False
    # A single function/class def would trigger toplevel reclassification
    return not (
        len(cell.mod.body) == 1
        and isinstance(
            cell.mod.body[0],
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
        )
    )


def _has_trailing_comment(cell: CellImpl) -> bool:
    """Whether the cell's last nonblank line is an unindented comment."""
    # Only blank lines and comments can follow the last statement.
    body = cell.mod.body
    tail = split_source_lines(cell.code)[body[-1].end_lineno if body else 0 :]
    return next(
        (line.startswith("#") for line in reversed(tail) if line.strip()),
        False,
    )


@dataclass(frozen=True)
class CellAnalysis:
    """Cell-local facts used to resolve and render a notebook."""

    code: str
    markdown: str | None
    defs: frozenset[Name]
    refs: frozenset[Name]
    sql_refs: frozenset[Name]
    is_async: bool
    strip_bare_return: bool
    trailing_blank_line: bool
    trailing_comment: bool
    toplevel_variable: VariableData | None
    init_variable_data: dict[Name, VariableData]

    @classmethod
    def from_cell(cls, cell: CellImpl) -> CellAnalysis:
        toplevel_variable = cell.toplevel_variable
        strip_bare_return = _can_strip_bare_return(cell)
        return cls(
            code=cell.code,
            markdown=cell.markdown,
            defs=frozenset(cell.defs),
            refs=frozenset(cell.refs),
            sql_refs=frozenset(cell.sql_refs),
            is_async=cell.is_coroutine(),
            strip_bare_return=strip_bare_return,
            trailing_blank_line=(bool(cell.defs) or not strip_bare_return)
            and _needs_trailing_blank_line(cell.mod, cell.code),
            trailing_comment=toplevel_variable is not None
            and _has_trailing_comment(cell),
            toplevel_variable=toplevel_variable,
            init_variable_data=cell.init_variable_data,
        )

    def copy_for_extraction(self) -> CellAnalysis:
        # Variable metadata is mutable and exposed by TopLevelExtraction.
        top, variables = deepcopy(
            (self.toplevel_variable, self.init_variable_data)
        )
        return replace(
            self, toplevel_variable=top, init_variable_data=variables
        )
