# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import io
import token as token_types
import warnings
from pathlib import Path
from tokenize import TokenInfo, tokenize
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    TypeVar,
    cast,
)

from marimo._ast.dedent import dedent_cell_code, fixed_dedent
from marimo._ast.names import DEFAULT_CELL_NAME, SETUP_CELL_NAME
from marimo._schemas.serialization import (
    AppInstantiation,
    CellDef,
    ClassCell,
    FunctionCell,
    Header,
    NotebookSerialization,
    SetupCell,
    UnparsableCell,
    Violation,
)
from marimo._utils.gc_pause import gc_paused

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import TypeAlias


FnNode: TypeAlias = ast.FunctionDef | ast.AsyncFunctionDef
CellNode: TypeAlias = FnNode | ast.ClassDef
Node: TypeAlias = ast.stmt | ast.expr


V = TypeVar("V")
U = TypeVar("U")


def ast_parse(
    contents: str, suppress_warnings: bool = True, **kwargs: Any
) -> ast.Module:
    if not suppress_warnings:
        return cast(ast.Module, ast.parse(contents, **kwargs))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=SyntaxWarning)
        # The SyntaxWarning is suppressed only inside this `with` block
        return cast(ast.Module, ast.parse(contents, **kwargs))


def split_source_lines(text: str) -> list[str]:
    r"""Split source into lines the way `ast`/`tokenize` count them.

    Unlike `str.splitlines()`, this only treats `\n`, `\r`, and `\r\n` as
    line breaks. `str.splitlines()` additionally splits on `\f`, `\v`, the
    `\x1c`-`\x1e` separators, and Unicode line separators.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def unwrap_cell_body(formatted: str) -> str:
    """Extract the body of a wrapped `def _():` cell after ruff formatting.

    Used by RuffFormatter to unwrap cells that were temporarily wrapped in a
    dummy function so ruff applies function-scope blank-line rules (E301)
    instead of file-scope rules (E302).
    """
    tree = ast_parse(formatted)
    fn = tree.body[0]
    if not isinstance(fn, ast.FunctionDef):
        raise ValueError(
            f"Expected a FunctionDef node, got {type(fn).__name__}"
        )
    # The `def _():` header is a single line, so everything from `fn.lineno`
    # (the first body line) through the end of the source is the cell body.
    # Extracting this whole span rather than statement offsets keeps comments
    # and decorators, which have no AST nodes of their own and would otherwise
    # fall outside the first/last statement's line and column offsets.
    start_lineno = fn.lineno

    extractor = Extractor(formatted)
    raw = extractor.extract_from_offsets(
        start_lineno, 0, len(extractor.lines) - 1, None
    )
    return fixed_dedent(raw).strip()


def extract_lineno(node: Node) -> int:
    if not isinstance(
        node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.ClassDef)
    ):
        return node.lineno

    # In the case of a decorated function etc., we should not point to the body,
    # but instead the first line.
    decorator = get_valid_decorator(node)
    if not decorator or not decorator.end_lineno:
        return node.lineno
    return decorator.end_lineno


class MarimoFileError(Exception):
    pass


class NonMarimoPythonScriptError(Exception):
    pass


class Extractor:
    """Helper to extract AST nodes to schema/serialization ir."""

    @staticmethod
    def from_file(filename: str | Path) -> Extractor:
        return Extractor(contents=Path(filename).read_text(encoding="utf-8"))

    def __init__(self, contents: str):
        self.contents = contents.strip()
        self.lines = split_source_lines(self.contents) if self.contents else []

    def extract_from_offsets(
        self,
        lineno: int,
        col_offset: int,
        end_lineno: int,
        end_col_offset: int | None,
    ) -> str:
        if lineno == end_lineno:
            return self.lines[lineno][col_offset:end_col_offset]
        if lineno + 1 == end_lineno:
            return "\n".join(
                [
                    self.lines[lineno][col_offset:],
                    self.lines[end_lineno][:end_col_offset],
                ]
            )
        return "\n".join(
            [
                self.lines[lineno][col_offset:],
                "\n".join(self.lines[lineno + 1 : end_lineno]),
                self.lines[end_lineno][:end_col_offset],
            ]
        )

    def extract_from_code(self, node: Node) -> ParseResult[str]:
        # NB. Ast line reference and col index is on a 1-indexed basis.
        lineno = node.lineno
        col_offset = node.col_offset
        violations: list[Violation] = []

        if hasattr(node, "decorator_list"):
            # From the ast, having a decorator list means we are either a
            # function or a class.
            if not isinstance(
                node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.ClassDef)
            ):
                raise RuntimeError("Expected a function or class definition")

            # Scrub past the decorator + 1, lineno 1 index -1
            decorator: ast.expr | None
            if len(node.decorator_list) and (
                decorator := get_valid_decorator(node)
            ):
                # We may have a decorator between cell decorator and function.
                # This is invalid serialization, but still possible.
                if len(node.decorator_list) > 1 and is_cell_decorator(
                    decorator, allowed=("cell",)
                ):
                    # We just take the last decorator in this case, which will
                    # be removed on serialization.
                    violations.append(
                        Violation(
                            "Multiple decorators found, only @app.cell is valid.",
                            lineno=decorator.lineno,
                            col_offset=decorator.col_offset,
                        )
                    )

                    decorator = node.decorator_list[-1]
                lineno = _none_to_0(decorator.end_lineno)
                col_offset = decorator.col_offset - 1
            else:
                lineno -= 1

        block_types = (
            ast.AsyncFunctionDef,
            ast.FunctionDef,
            ast.ClassDef,
            ast.With,
            ast.AsyncWith,
        )
        last_lineno = _none_to_0(node.end_lineno) - 1
        last_line = self.lines[last_lineno]
        # AST columns count UTF-8 bytes, but string slices count characters.
        end_col_offset: int | None = len(
            last_line.encode("utf-8")[
                : _none_to_0(node.end_col_offset)
            ].decode("utf-8", errors="ignore")
        )
        # The AST end offset stops short of a comment on the last line.
        rest = last_line[end_col_offset:]
        if isinstance(node, block_types) and rest.lstrip().startswith("#"):
            end_col_offset = None
        code = self.extract_from_offsets(
            lineno, col_offset, last_lineno, end_col_offset
        )

        # Capture trailing comments after the AST's end position for app.function
        # and the setup cell (which is in a with block).
        #
        # The AST doesn't include comments, so we look for lines after
        # node.end_lineno that are at the body indentation level.
        # We append trailing code BEFORE dedenting so both get dedented
        # by the same amount, preserving relative indentation.
        if isinstance(node, block_types) and len(node.body) > 0:
            end_lineno = _none_to_0(node.end_lineno)
            # Extract actual indentation from the first body line
            # (handles both tabs and spaces)
            first_body_line = self.lines[node.body[0].lineno - 1]
            body_indent = first_body_line[
                : len(first_body_line) - len(first_body_line.lstrip())
            ]
            # Skip if body is on the same line as the definition (e.g.,
            # `class Foo: ...` or `def f(): pass`) - empty indent would
            # match all lines incorrectly.
            if not body_indent:
                return ParseResult(fixed_dedent(code), violations=violations)

            # Find the extent of the body by consuming lines until we find
            # a line that is not indented at the body level.
            for line_idx in range(end_lineno, len(self.lines)):
                line = self.lines[line_idx]
                # Empty lines or lines at body indentation are included
                if not line.strip() or line.startswith(body_indent):
                    continue
                # Found a line not at the right indentation
                break
            else:
                line_idx = len(self.lines)

            if line_idx > end_lineno:
                trailing_code = "\n".join(
                    self.lines[end_lineno:line_idx]
                ).rstrip()
                if trailing_code:
                    code = code + "\n" + trailing_code

        return ParseResult(fixed_dedent(code), violations=violations)

    def to_cell_def(
        self, node: FnNode, kwargs: dict[str, Any]
    ) -> ParseResult[CellDef]:
        # A general note on the apparent brittleness of this code:
        #    - Ast line reference and col index is on a 1-indexed basis
        #    - Multiline statements need to be accounted for
        #    - Painstaking testing can be found in test/_ast/test_{load, parse}

        function_code_result = self.extract_from_code(node)
        violations = function_code_result.violations
        function_code = function_code_result.unwrap()

        lineno_offset, col_offset = extract_offsets_post_colon(
            function_code,
            block_start="def",
        )
        start_lineno = node.lineno + lineno_offset

        end_lineno = _none_to_0(node.end_lineno)
        end_col_offset = node.end_col_offset
        if not node.body:
            raise RuntimeError("Expected a non-empty definition body")
        if node.lineno - node.body[0].lineno == 0:
            # Quirk where the ellipse token seems to have a line index at
            # the end of the dots ...<
            if _is_ellipsis(getattr(node.body[0], "value", None)):
                col_offset += node.body[0].col_offset - 3
            else:
                col_offset += node.body[0].col_offset - 1
        else:
            col_offset = 0

        has_return = isinstance(node.body[-1], ast.Return)
        single_line = node.lineno - node.body[-1].lineno == 0
        if has_return:
            # we need to adjust for the trailing return statement
            # which is not included in the function body
            if len(node.body) > 1:
                end_lineno = max(
                    _none_to_0(node.body[-2].end_lineno),
                    node.body[-1].lineno - 1,
                )
                end_col_offset = len(self.lines[end_lineno - 1]) + 1
                if node.body[-1].end_lineno == end_lineno:
                    end_lineno = node.body[-1].lineno
                    end_col_offset = node.body[-1].col_offset

            # We're in the case where we have something like
            # @app.cell
            # def foo():
            #   # Just comments
            #   return
            else:
                # If we are on the same line as the return statement,
                # just return a blank cell.
                if start_lineno == node.body[0].lineno:
                    return ParseResult(
                        CellDef(
                            code="",
                            options=kwargs,
                            lineno=start_lineno,
                            col_offset=node.col_offset + col_offset,
                            end_lineno=start_lineno,
                            end_col_offset=len(self.lines[-1]),
                            name=getattr(node, "name", DEFAULT_CELL_NAME),
                        ),
                        violations=violations,
                    )
                else:
                    end_lineno = node.body[-1].lineno - 1
                    end_col_offset = None
        else:
            # The last statement's own end offset stops short of a comment
            # that shares its line.
            end_col_offset = len(self.lines[end_lineno - 1])

        # NB. node.[end_]lineno only captures the starting line of the
        # captured node, same with col_offset.
        # If the node spans multiple lines, then we need to adjust these
        # positions such that _all_ relevant text is captured.
        cell_code = self.extract_from_offsets(
            lineno=start_lineno - 1,
            col_offset=col_offset,
            end_lineno=end_lineno - 1,
            end_col_offset=end_col_offset,
        )

        # A comment's indentation is not significant, so the base
        # indentation comes from the first statement.
        first_line = self.lines[node.body[0].lineno - 1]
        indent = first_line[: len(first_line) - len(first_line.lstrip())]

        # NB: Feels pretty hacky, would love if someone had a suggestion for this
        # But the only other better way (I can see) is to drop down to the
        # toeknizer lever and handle it there + handle particular edge
        # cases.
        #
        # If the last value is not a return statement, we need to grab
        # trailing comments.
        if not has_return and not single_line:
            # Attempt to keep adding lines, and ensure it dedents to the correct
            # level
            new_end = end_lineno - 1
            for new_end in range(end_lineno, len(self.lines)):
                if not self.lines[new_end].strip() or self.lines[
                    new_end
                ].startswith(indent):
                    end_col_offset = len(self.lines[new_end])
                    continue
                new_end -= 1
                break
            if new_end > end_lineno:
                trailing_code = "\n".join(
                    self.lines[end_lineno : new_end + 1]
                ).rstrip()
                if trailing_code:
                    cell_code += "\n" + trailing_code
                end_lineno = new_end - 1

        if end_col_offset is None:
            end_col_offset = 0

        # Line positioning here is still consequential for correct stack tracing
        # produced in _ast.compiler.
        return ParseResult(
            CellDef(
                code=dedent_cell_code(cell_code, indent),
                options=kwargs,
                lineno=start_lineno - 1,
                col_offset=node.col_offset + col_offset,
                end_lineno=_none_to_0(node.end_lineno) + end_lineno,
                end_col_offset=_none_to_0(node.end_col_offset)
                + end_col_offset,
                name=getattr(node, "name", DEFAULT_CELL_NAME),
            ),
            violations=violations,
        )

    def to_setup_cell(self, node: Node) -> ParseResult[SetupCell]:
        kwargs, _violations = _maybe_kwargs(node.items[0].context_expr)  # type: ignore
        code_result = self.extract_from_code(node)
        _violations.extend(code_result.violations)
        code = code_result.unwrap()
        code = code.removesuffix("\npass")
        return ParseResult(
            SetupCell(
                code=code,
                options=kwargs,
                lineno=node.lineno,
                col_offset=node.col_offset,
                end_lineno=max(node.lineno, _none_to_0(node.end_lineno)),
                end_col_offset=_none_to_0(node.end_col_offset),
                name=SETUP_CELL_NAME,
            ),
            violations=_violations,
        )

    def to_cell(
        self, node: Node, attribute: str | None = None
    ) -> ParseResult[CellDef]:
        """Convert an AST node to a CellDef."""
        violations: list[Violation] = []
        if isinstance(
            node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            decorator = get_valid_decorator(node)
            kwargs, _violations = _maybe_kwargs(decorator)
            violations.extend(_violations)
            if attribute is None and decorator is not None:
                if isinstance(decorator, ast.Call):
                    if not hasattr(decorator.func, "attr"):
                        raise MarimoFileError(
                            "Invalid decorator, expected form `@app.fn`"
                        )
                    attribute = decorator.func.attr
                else:
                    attribute = decorator.attr

            # switch on app.cell vs app.function
            if attribute == "cell":
                if not isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    raise ValueError("@app.cell cannot be used on classes.")
                cell_result = self.to_cell_def(node, kwargs)
                violations.extend(cell_result.violations)
                return ParseResult(cell_result.unwrap(), violations=violations)
            cell_types: dict[str | None, type[CellDef]] = {
                "function": FunctionCell,
                "class_definition": ClassCell,
            }
            cell_type = cell_types.get(attribute, None)
            if cell_type is not None:
                code_result = self.extract_from_code(node)
                violations.extend(code_result.violations)
                return ParseResult(
                    cell_type(
                        code=code_result.unwrap(),
                        _ast=node,
                        options=kwargs,
                    ),
                    violations=violations,
                )

            raise MarimoFileError(f"Unsupported cell type. {attribute}")
        elif is_unparsable_cell(node):
            # These are all captured by is_unparsable_cell
            # but mypy is struggling.
            kwargs, _violations = _eval_kwargs(node.value.keywords)  # type: ignore
            violations.extend(_violations)
            raw_string_node = node.value.args[0]  # type: ignore
            if not isinstance(raw_string_node, ast.Constant) or not isinstance(
                raw_string_node.value, str
            ):
                violations.append(
                    Violation(
                        f"Expected string constant in unparsable cell, got {type(raw_string_node).__name__}",
                        lineno=node.lineno,
                        col_offset=node.col_offset,
                    )
                )
                unparsable_code = ""
            else:
                unparsable = raw_string_node.value
                unparsable_code = fixed_dedent(unparsable).strip()

            return ParseResult(
                UnparsableCell(
                    code=unparsable_code,
                    options=kwargs,
                    _ast=node,
                ),
                violations=violations,
            )

        raise MarimoFileError(
            "Unexpected node type for cell extraction. "
            "Please report this issue to the Marimo team with "
            "your code if possible: "
            "github.com/marimo-team/marimo/issues"
        )


class ParseResult(Generic[V]):
    """Helper class to bundle "violations" and results"""

    __slots__ = ("_value", "_violations")

    def __init__(
        self,
        value: V | None = None,
        violations: list[Violation] | None = None,
    ) -> None:
        self._value = value
        self._violations = []
        if violations is not None:
            self._violations = violations

    @property
    def violations(self) -> list[Violation]:
        return self._violations

    def __bool__(self) -> bool:
        return self._value is not None

    def unwrap(self) -> V:
        return cast(V, self._value)


class Parser:
    """
    Parser scrubs through tokens given a file to extract relevant parts of
    the notebook.
    """

    @staticmethod
    def from_file(filename: str | Path) -> Parser:
        return Parser(
            contents=Path(filename).read_text(encoding="utf-8"),
            filepath=str(filename),
        )

    def __init__(self, contents: str, filepath: str = "<marimo>"):
        self.extractor = Extractor(contents=contents)
        self.filepath = filepath
        self._scanner_generated_lines: frozenset[int] = frozenset()

    def node_stack(self) -> PeekStack[Node]:
        try:
            tree = ast_parse(
                self.extractor.contents or "",
                filename=self.filepath,
                suppress_warnings=False,
            )
            return PeekStack(iter(tree.body))
        except SyntaxError:
            # File has syntax errors — use scanner to recover individual cells.
            # Never re-raise: parse_notebook must return a best-effort result
            # so --watch and IPC are never broken by a syntax error.
            from marimo._ast.scanner import scan_parse_fallback

            nodes, scanner_lines = scan_parse_fallback(
                self.extractor.contents or "", self.filepath
            )
            self._scanner_generated_lines = scanner_lines
            return PeekStack(iter(nodes))

    def parse_header(self, body: PeekStack[Node]) -> ParseResult[Header]:
        # header? = (docstring | comments)*
        while node := next(body):
            # Just string, comments are stripped
            if not is_string(node):
                break

        if not node:
            end_lineno = len(self.extractor.lines) - 1
            end_col_offset = len(self.extractor.lines[-1])
            return ParseResult(
                Header(
                    lineno=0,
                    col_offset=0,
                    end_lineno=end_lineno,
                    end_col_offset=end_col_offset,
                    value=self.extractor.extract_from_offsets(
                        0, 0, end_lineno, end_col_offset
                    ),
                )
            )

        return ParseResult(
            Header(
                lineno=0,
                col_offset=0,
                end_lineno=node.lineno - 1,
                end_col_offset=node.col_offset,
                value=self.extractor.extract_from_offsets(
                    0, 0, node.lineno - 1, node.col_offset
                ),
            )
        )

    def parse_import(self, body: PeekStack[Node]) -> ParseResult[Node]:
        # app = import marimo + __generated_with + App(kwargs*)
        violations: list[Violation] = []

        # Attempt to find import statement
        node = body.last
        while node:
            if isinstance(node, ast.Import) and is_marimo_import(node):
                if node.names[0].asname:
                    violations.append(
                        Violation(
                            MARIMO_ALIAS_VIOLATION,
                            node.lineno,
                        )
                    )
                return ParseResult(node, violations=violations)
            violations.append(
                Violation(
                    UNEXPECTED_STATEMENT_MARIMO_IMPORT_VIOLATION,
                    lineno=node.lineno,
                )
            )
            node = next(body)
        return ParseResult(violations=violations)

    def parse_version(self, body: PeekStack[Node]) -> ParseResult[str]:
        # __generated_with not being correctly set should not break marimo.
        violations: list[Violation] = []
        next(body)
        node = body.last
        version = _maybe_version(node) if node else None
        if not version:
            lineno = node.lineno if node else 0
            violations.append(
                Violation(
                    EXPECTED_GENERATED_WITH_VIOLATION,
                    lineno=lineno,
                )
            )
        else:
            # dequeue since version was consumed
            next(body)
        return ParseResult(version, violations=violations)

    def parse_app(
        self, body: PeekStack[Node], import_alias: str = "marimo"
    ) -> ParseResult[AppInstantiation]:
        # app = import marimo + __generated_with + App(kwargs*)
        violations: list[Violation] = []
        node = body.last
        while node:
            if is_app_def(node, import_alias=import_alias):
                # type caught by is_app_def
                _kwargs, _violations = _eval_kwargs(node.value.keywords)  # type: ignore
                violations.extend(_violations)
                return ParseResult(
                    AppInstantiation(
                        options=_kwargs,
                    ),
                    violations=violations,
                )
            violations.append(
                Violation(
                    UNEXPECTED_STATEMENT_APP_INIT_VIOLATION,
                    node.lineno,
                )
            )
            node = next(body)

        return ParseResult(violations=violations)

    def parse_setup(self, body: PeekStack[Node]) -> ParseResult[SetupCell]:
        # setup? = Async?With(kwargs*, stmt*)
        violations: list[Violation] = []
        node = body.last
        maybe_setup = node
        while node:
            if is_cell(maybe_setup := body.peek()):
                break
            node = next(body)
            if not node:
                return ParseResult(violations=violations)
            violations.append(
                Violation(
                    UNEXPECTED_STATEMENT_CELL_DEF_VIOLATION,
                    node.lineno,
                )
            )

        if maybe_setup and is_setup_cell(maybe_setup):
            next(body)
            setup_result = self.extractor.to_setup_cell(maybe_setup)
            violations.extend(setup_result.violations)
            return ParseResult(
                setup_result.unwrap(),
                violations=violations,
            )
        return ParseResult(violations=violations)

    def parse_body(self, body: PeekStack[Node]) -> ParseResult[list[CellDef]]:
        # Continue with remainder of body
        cells = []
        violations: list[Violation] = []

        while node := next(body):
            if is_body_cell(node):
                cell_result = self.extractor.to_cell(node)
                violations.extend(cell_result.violations)
                cell = cell_result.unwrap()
                # Scanner-generated unparsable cells indicate a syntax
                # error in the original cell source.
                if (
                    isinstance(cell, UnparsableCell)
                    and node.lineno in self._scanner_generated_lines
                ):
                    violations.append(
                        Violation(
                            SCANNER_UNPARSABLE_CELL_VIOLATION,
                            lineno=node.lineno,
                        )
                    )
                cells.append(cell)
            elif is_run_guard(node):
                break
            else:
                violations.append(
                    Violation(
                        UNEXPECTED_STATEMENT_BODY_CELL_VIOLATION,
                        node.lineno,
                    )
                )
        return ParseResult(
            cells,
            violations=violations,
        )


class PeekStack(Generic[U]):
    """Builtins don't have a peek, which is useful here."""

    def __init__(self, iterable: Iterator[U]):
        self._iterable = iterable
        self._next: U | None = None
        self.last: U | None = None

    def __next__(self) -> U | None:
        if self._next:
            self.last = self._next
            self._next = None
        else:
            try:
                self.last = next(self._iterable)
            except StopIteration:
                self.last = None
        return self.last

    def peek(self) -> U | None:
        if self._next:
            return self._next
        try:
            self._next = next(self._iterable)
        except StopIteration:
            self._next = None
        return self._next


def _maybe_kwargs(
    node: ast.expr | None,
) -> tuple[dict[str, Any], list[Violation]]:
    if isinstance(node, ast.Call):
        return _eval_kwargs(node.keywords)
    elif node is None or isinstance(node, ast.Attribute):
        return {}, []
    raise MarimoFileError(f"Provided node ({node}) is not an attribute.")


def _maybe_version(node: Node) -> str | None:
    # Expected ast:
    #
    #    Assign(
    #      targets=[
    #        Name(id='__generated_with', ctx=Store())],
    #      value=Constant(value=...)
    #    )
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "__generated_with"
        and isinstance(node.value, ast.Constant)
    ):
        return str(node.value.value)
    return None


def _eval_kwargs(
    keywords: list[ast.keyword],
) -> tuple[dict[str, Any], list[Violation]]:
    """Convert a list of keyword arguments to a dictionary."""
    kwargs = {}
    violations = []
    for kw in keywords:
        # Only accept Constants, or lists of constants
        if kw.arg and isinstance(kw.value, ast.Constant):
            kwargs[kw.arg] = kw.value.value
        elif kw.arg and isinstance(kw.value, ast.List):
            list_values = []
            for elt in kw.value.elts:
                if isinstance(elt, ast.Constant):
                    list_values.append(elt.value)
                else:
                    violations.append(
                        Violation(
                            UNEXPECTED_KEYWORD_VALUE_VIOLATION,
                            lineno=elt.lineno,
                            col_offset=elt.col_offset,
                        )
                    )
            kwargs[kw.arg] = list_values
        else:
            violations.append(
                Violation(
                    UNEXPECTED_KEYWORD_VALUE_VIOLATION,
                    lineno=kw.lineno,
                    col_offset=kw.col_offset,
                )
            )
    return kwargs, violations


def _none_to_0(n: int | None) -> int:
    return n if n is not None else 0


def extract_offsets_post_colon(
    function_code: str, block_start: str = "def"
) -> tuple[int, int]:
    # tokenize to find the start of the function body, including
    # comments --- we have to use tokenize because the ast treats the first
    # line of code as the starting line of the function body, whereas we
    # want the first indented line after the signature
    tokens = PeekStack(
        tokenize(io.BytesIO(function_code.encode("utf-8")).readline)
    )

    def_node: TokenInfo | None = None
    while token := next(tokens):
        if token.type == token_types.NAME and token.string == block_start:
            def_node = token
            break
    if def_node is None:
        raise RuntimeError("Function definition was not found")

    paren_counter: int | None = None
    token = tokens.peek()
    while token := next(tokens):
        if token.type == token_types.OP and token.string == "(":
            paren_counter = 1 if paren_counter is None else paren_counter + 1
        elif token.type == token_types.OP and token.string == ")":
            if paren_counter is None:
                raise RuntimeError(
                    "Unexpected closing parenthesis before function parameters"
                )
            paren_counter -= 1

        # NB. Paren counter is initially _None_
        # So this doesn't activate until we see the first paren.
        if paren_counter == 0:
            break
        elif paren_counter is None:
            # In the setup block case, parens are not bound to be present.
            next_token = tokens.peek()
            if (
                next_token
                and next_token.type == token_types.OP
                and next_token.string == ":"
            ):
                paren_counter = 0
                break

    if paren_counter != 0:
        raise RuntimeError("Unbalanced function parameter parentheses")

    while token := next(tokens):
        if token.type == token_types.OP and token.string == ":":
            break

    after_colon = next(tokens)
    if not after_colon:
        raise RuntimeError("Expected a token after the function signature")
    start_line: int
    start_col: int
    if after_colon.type == token_types.NEWLINE:
        fn_body_token = next(tokens)
        if not fn_body_token:
            raise RuntimeError("Expected a function body token")
        start_line = fn_body_token.start[0] - 1
        start_col = 0
    elif after_colon.type == token_types.COMMENT:
        newline_token = next(tokens)
        if not newline_token:
            raise RuntimeError("Expected a newline token")
        if newline_token.type != token_types.NEWLINE:
            raise RuntimeError(
                "Expected a newline after the function signature"
            )
        fn_body_token = next(tokens)
        if not fn_body_token:
            raise RuntimeError("Expected a function body token")
        start_line = fn_body_token.start[0] - 1
        start_col = 0
    else:
        # function body starts on same line as definition, such as in
        # the following examples:
        #
        # def foo(): pass
        #
        # def foo(): x = 0; return x
        #
        # def foo(): x = """
        #
        # """; return x
        fn_body_token = after_colon
        start_line = fn_body_token.start[0] - 1
        start_col = fn_body_token.start[1]

    col_offset = fn_body_token.end[1] - start_col
    return start_line, col_offset


def is_equal_ast(
    basis: ast.AST | list[ast.AST] | None,
    other: ast.AST | list[ast.AST] | None,
) -> bool:
    """Compare two AST nodes for equality."""
    if type(basis) is not type(other):
        return False
    elif basis is None or other is None:
        return basis == other
    elif isinstance(basis, list):
        if not isinstance(other, list):
            raise RuntimeError("Expected matching AST list fields")
        if len(basis) != len(other):
            return False
        return all(
            is_equal_ast(a, b) for a, b in zip(basis, other, strict=False)
        )

    for key, value in vars(basis).items():
        # Scrub positional data not relevant for comparison.
        if key in {
            "lineno",
            "end_lineno",
            "col_offset",
            "end_col_offset",
            "ctx",
        }:
            continue
        other_value = getattr(other, key, None)
        if isinstance(value, (ast.AST, list, type(None))):
            return is_equal_ast(value, other_value)
        elif value != other_value:
            return False
    return True


def get_valid_decorator(
    node: CellNode,
) -> ast.Attribute | ast.Call | None:
    valid_decorators = (
        "cell",
        "function",
        "class_definition",
    )
    for decorator in node.decorator_list:
        if (
            isinstance(decorator, ast.Call)
            and getattr(decorator.func, "attr", None) in valid_decorators
        ) or (
            isinstance(decorator, ast.Attribute)
            and decorator.attr in valid_decorators
        ):
            return decorator
    return None


def is_marimo_import(node: ast.Import) -> bool:
    return node.names[0].name == "marimo"


def is_string(node: Node) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def is_app_def(node: Node, import_alias: str = "marimo") -> bool:
    # Expected Ast:
    #
    #    Assign(
    #      targets=[
    #        Name(id='app', ctx=Store())],
    #      value=Call(
    #        func=Attribute(
    #          value=Name(id='marimo', ctx=Load()),
    #          attr='App',
    #          ctx=Load()),
    #        args=[],
    #        keywords=[
    #          keyword(
    #            arg=...,
    #            value=Constant(value=...)),
    #        ]
    #      )
    #    )
    # A bit obnoxious as a huge conditional, but also better for line coverage.
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "app"
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and isinstance(node.value.func.value, ast.Name)
        and node.value.func.value.id == import_alias
        and node.value.func.attr == "App"
    )


def is_cell_decorator(
    decorator: ast.expr,
    *,
    allowed: tuple[str, ...],
) -> bool:
    if isinstance(decorator, ast.Attribute):
        return (
            isinstance(decorator.value, ast.Name)
            and decorator.value.id == "app"
            and decorator.attr in allowed
        )
    elif isinstance(decorator, ast.Call):
        return is_cell_decorator(decorator.func, allowed=allowed)
    return False


def is_unparsable_cell(node: Node) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and isinstance(node.value.func.value, ast.Name)
        and node.value.func.value.id == "app"
        and node.value.func.attr == "_unparsable_cell"
        and len(node.value.args) == 1
    )


def is_body_cell(node: Node) -> bool:
    # should have decorator @app.cell, @app.function, @app.class_definition
    return (
        isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef, ast.ClassDef))
        and (decorator := get_valid_decorator(node))
        and is_cell_decorator(
            decorator, allowed=("cell", "function", "class_definition")
        )
    ) or is_unparsable_cell(node)


def _is_ellipsis(node: Node | None) -> bool:
    if node is None:
        return False
    # ast.Ellipsis is deprecated in 3.12+ and removed in 3.14
    # Use ast.Constant check which works across all Python versions
    return isinstance(node, ast.Constant) and node.value is ...


def _is_setup_call(node: Node) -> bool:
    if isinstance(node, ast.Attribute):
        return (
            isinstance(node.value, ast.Name)
            and node.value.id == "app"
            and node.attr == "setup"
        )
    elif isinstance(node, ast.Call):
        return _is_setup_call(node.func)
    return False


def is_setup_cell(node: Node) -> bool:
    return (
        isinstance(node, (ast.AsyncWith, ast.With))
        and len(node.items) == 1
        and _is_setup_call(node.items[0].context_expr)
    )


def is_cell(node: Node | None) -> bool:
    return bool(node and (is_setup_cell(node) or is_body_cell(node)))


def is_run_guard(node: Node | None) -> bool:
    basis = ast_parse('if __name__ == "__main__": app.run()').body[0]
    return bool(node and is_equal_ast(basis, node))


@gc_paused()
def parse_notebook(
    contents: str, filepath: str = "<marimo>"
) -> NotebookSerialization | None:
    parser = Parser(contents, filepath=filepath)
    if not parser.extractor.contents:
        return None

    violations: list[Violation] = []
    cells: list[CellDef] = []

    body: PeekStack[Node] = parser.node_stack()

    header_result = parser.parse_header(body)
    violations.extend(header_result.violations)
    header = header_result.unwrap()

    if not (import_result := parser.parse_import(body)):
        violations.append(
            Violation(
                ONLY_HEADER_EXTRACTED_VIOLATION,
                lineno=1,
            )
        )

        remaining = parser.extractor.contents[len(header.value) :]
        if remaining.strip():
            # just a header is fine, anything else we would ignore and override
            violations.append(
                Violation(
                    NON_MARIMO_PYTHON_SCRIPT_VIOLATION,
                    lineno=header.end_lineno + 2 if header.value else 1,
                )
            )

        return NotebookSerialization(
            header=Header(
                lineno=0,
                col_offset=0,
                end_lineno=len(parser.extractor.lines),
                end_col_offset=len(parser.extractor.lines[-1]),
                value=parser.extractor.contents,
            ),
            version=None,
            app=AppInstantiation(),
            cells=[],
            violations=violations,
            valid=False,
            filename=filepath,
        )
    violations.extend(import_result.violations)
    # Extract import alias for the reference
    # Import(names=[alias(name='marimo', asname='mo')])
    import_alias = "marimo"
    if import_result:
        imported_node = import_result.unwrap()
        if isinstance(imported_node, ast.Import):
            import_alias = (
                imported_node.names[0].asname or imported_node.names[0].name
            )

    version = None
    if version_result := parser.parse_version(body):
        version = version_result.unwrap()
    violations.extend(version_result.violations)

    if not (app_result := parser.parse_app(body, import_alias=import_alias)):
        raise MarimoFileError("`marimo.App` definition expected.")
    app = app_result.unwrap()
    violations.extend(app_result.violations)

    setup_result = parser.parse_setup(body)
    violations.extend(setup_result.violations)
    if setup_cell := setup_result.unwrap():
        cells.append(setup_cell)

    if is_run_guard(body.last):
        return NotebookSerialization(
            header=header,
            version=version,
            app=app,
            violations=violations,
            cells=cells,
            filename=filepath,
        )

    body_result = parser.parse_body(body)
    cells.extend(body_result.unwrap())
    violations.extend(body_result.violations)

    # Expected a run guard, but that's OK.
    if not is_run_guard(body.last):
        violations.append(Violation(EXPECTED_RUN_GUARD_VIOLATION))

    return NotebookSerialization(
        header=header,
        version=version,
        app=app,
        cells=cells,
        violations=violations,
        filename=filepath,
    )


# Violation message constants
MARIMO_ALIAS_VIOLATION = "`marimo` is typically not imported with an alias. "
UNEXPECTED_STATEMENT_MARIMO_IMPORT_VIOLATION = (
    "Unexpected statement (expected marimo import)"
)
EXPECTED_GENERATED_WITH_VIOLATION = (
    "Expected `__generated_with` assignment for marimo version number."
)
UNEXPECTED_STATEMENT_APP_INIT_VIOLATION = (
    "Unexpected statement, expected App initialization."
)
UNEXPECTED_STATEMENT_CELL_DEF_VIOLATION = (
    "Unexpected statement, expected cell definitions."
)
UNEXPECTED_STATEMENT_BODY_CELL_VIOLATION = (
    "Unexpected statement, expected body cell definition."
)
UNEXPECTED_KEYWORD_VALUE_VIOLATION = "Unexpected value for keyword argument"
ONLY_HEADER_EXTRACTED_VIOLATION = "Only able to extract header."
NON_MARIMO_PYTHON_SCRIPT_VIOLATION = "non-marimo Python content beyond header"
NON_MARIMO_MARKDOWN_VIOLATION = "markdown without marimo cells or metadata"
EXPECTED_RUN_GUARD_VIOLATION = "Expected run guard statement"
SCANNER_UNPARSABLE_CELL_VIOLATION = (
    "Cell contains a syntax error and could not be parsed"
)

# Soft violations are auto-corrected on save with no data loss.
# Any violation NOT in this set is considered "hard" (potential data loss).
SOFT_VIOLATIONS: frozenset[str] = frozenset(
    {
        MARIMO_ALIAS_VIOLATION,
        EXPECTED_GENERATED_WITH_VIOLATION,
        EXPECTED_RUN_GUARD_VIOLATION,
    }
)


def all_violations_soft(violations: list[Violation]) -> bool:
    """Check if all violations are soft (auto-corrected on save)."""
    return all(v.description in SOFT_VIOLATIONS for v in violations)


def is_non_marimo_python_script(notebook: NotebookSerialization) -> bool:
    return any(
        (v.description == NON_MARIMO_PYTHON_SCRIPT_VIOLATION)
        for v in notebook.violations
    )


def is_non_marimo_markdown(notebook: NotebookSerialization) -> bool:
    return any(
        (v.description == NON_MARIMO_MARKDOWN_VIOLATION)
        for v in notebook.violations
    )
