# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from marimo._ast import codegen
from marimo._ast.cell import CellConfig
from marimo._ast.compiler import extract_markdown
from marimo._ast.visitor import ScopedVisitor
from marimo._schemas.serialization import CellDef, NotebookSerialization

if TYPE_CHECKING:
    from collections.abc import Sequence

    from marimo._ast.cell import Cell, CellImpl

DEFAULT_MARKDOWN_PREFIX = "r"


def _escape_triple_quotes(source: str, quote: str) -> str | None:
    # Mirrors escapeTripleQuotes in markdown-parser.ts
    runs = f"(?:{quote}{{3}})+(?!{quote})"
    if re.search(rf"(?<!\\)(?:\\\\)*\\{runs}", source):
        return None
    triple = quote * 3
    return re.sub(
        runs, lambda run: run.group().replace(triple, "\\" + triple), source
    )


def markdown_to_marimo(
    source: str, prefix: str = DEFAULT_MARKDOWN_PREFIX
) -> str:
    # NB. This should be kept in sync with the logic in
    # packages/smart-cells/src/parsers/markdown-parser.ts::transformOut

    # 6 quotes in a row breaks
    if not source:
        source = " "

    # Jupyter stores literal Markdown even when the original was an f-string.
    if "f" in prefix.lower():
        source = source.replace("{", "{{").replace("}", "}}")

    raw = "r" in prefix.lower()
    delimiters: tuple[str, ...]
    if not raw:
        # Non-raw strings evaluate an authored `\"""` under either delimiter;
        # only the `"""` escape rejects it.
        delimiters = ('"',)
    elif '"""' in source and "'''" not in source:
        # Prefer a delimiter the body does not contain: escapes survive in raw
        # strings and render as backslashes in code blocks.
        delimiters = ("'",)
    else:
        delimiters = ('"', "'")

    for quote in delimiters:
        escaped = _escape_triple_quotes(source, quote)
        if escaped is not None:
            return codegen.construct_markdown_call(escaped, quote * 3, prefix)

    if not raw:
        # Evaluates back to the body, keeping a backslash before `"""`.
        return codegen.construct_markdown_call(
            source.replace('"""', '\\"\\"\\"'), '"""', prefix
        )

    # Neither delimiter can hold this body losslessly.
    return codegen.construct_markdown_call(
        source.replace('""', '"\\"'), '"""', prefix
    )


def sql_to_marimo(
    source: str,
    table: str,
    hide_output: bool = False,
    engine: str | None = None,
) -> str:
    terminal_options = [codegen.indent_text('"""')]
    if hide_output:
        terminal_options.append(codegen.indent_text("output=False"))
    if engine:
        terminal_options.append(codegen.indent_text(f"engine={engine}"))

    return "\n".join(
        [
            f"{table} = mo.sql(",
            # f-string: expected for sql
            codegen.indent_text('f"""'),
            codegen.indent_text(source),
            ",\n".join(terminal_options),
            ")",
        ]
    )


def needs_marimo_import(sources: Sequence[str]) -> bool:
    """Whether a cell starts with `mo.md(` or calls `mo.sql(` while no cell
    defines `mo`."""

    def uses_mo(source: str) -> bool:
        return source.startswith("mo.md(") or "mo.sql(" in source

    def defines_mo(source: str) -> bool:
        if "mo" not in source:
            return False
        visitor = ScopedVisitor()
        try:
            visitor.visit(ast.parse(source))
        except SyntaxError:
            # IPython magics don't parse, and marimo rejects `import *`.
            return any(
                line.startswith(("import ", "from "))
                and "marimo as mo" in line
                for line in source.split("\n")
            )
        return "mo" in visitor.defs

    return any(uses_mo(source) for source in sources) and not any(
        defines_mo(source) for source in sources
    )


def with_marimo_import(
    notebook: NotebookSerialization,
) -> NotebookSerialization:
    """Prepend a hidden `import marimo as mo` cell if `needs_marimo_import`."""
    if not needs_marimo_import([cell.code for cell in notebook.cells]):
        return notebook
    import_cell = CellDef(
        code="import marimo as mo",
        options=CellConfig(hide_code=True).asdict(),
    )
    return replace(notebook, cells=[import_cell, *notebook.cells])


def get_markdown_from_cell(cell: CellImpl | Cell, code: str) -> str | None:
    """Attempt to extract markdown from a cell, or return None"""

    if not (cell.refs == {"mo"} and not cell.defs):
        return None
    markdown = extract_markdown(code)
    literal = re.match(r'\s*mo\.md\(\s*([fFrR]*)("""|\'\'\')', code)
    if markdown is None or literal is None:
        return markdown
    prefix, quote = literal.groups()
    if "r" not in prefix.lower() or "\\" + quote not in markdown:
        return markdown
    # Raw strings keep the escape `markdown_to_marimo` adds when the body
    # holds both triple quotes. Drop it only where conversion would add it
    # back, so an authored backslash stays.
    unescaped = markdown.replace("\\" + quote, quote)
    if extract_markdown(markdown_to_marimo(unescaped, prefix)) == markdown:
        return unescaped
    return markdown
