# Copyright 2026 Marimo. All rights reserved.
"""The host's analyzer reports names, syntax errors, conflicts, and cycles."""

from __future__ import annotations

import asyncio
import random
import threading
from unittest.mock import Mock

import pytest
from inline_snapshot import snapshot

from marimo._ast.cell import CellImpl
from marimo._ast.compiler import compile_cell
from marimo._ast.definition_range import find_definition_range
from marimo._core import protocol
from marimo._core.document import Document, DocumentCell
from marimo._dependencies.dependencies import DependencyManager
from marimo._runtime.dataflow import DirectedGraph
from marimo._server.host.analysis import CellAnalyzer, HostAnalyzer
from marimo._types.ids import CellId_t


def document_snapshot(codes: dict[str, str]) -> Document:
    return Document(
        [DocumentCell(cid, code) for cid, code in codes.items()],
        {},
    )


def analyze(
    codes: dict[str, str],
) -> dict[protocol.CellId, protocol.CellAnalysis]:
    return CellAnalyzer()(document_snapshot(codes))


def test_deletion_depends_on_readers_as_well_as_the_definition() -> None:
    cells = analyze({"a": "x = 1", "b": "print(x)", "c": "del x"})
    parents = cells["c"].parents
    assert isinstance(parents, tuple)
    assert set(parents) == {"a", "b"}


@pytest.mark.skipif(
    not DependencyManager.duckdb.has(), reason="Requires duckdb"
)
def test_qualified_sql_parent_is_the_table_in_the_referenced_schema() -> None:
    cells = analyze(
        {
            "a": 'mo.sql("CREATE TABLE one.t (id INT)")',
            "b": 'mo.sql("CREATE TABLE two.t (id INT)")',
            "c": 'mo.sql("SELECT * FROM one.t")',
        }
    )
    assert cells["a"].defs == ("one.t",)
    assert cells["b"].defs == ("two.t",)
    assert cells["c"].refs == ("one.t",)
    assert cells["c"].parents == ("a",)


def render_diagnostics(
    codes: dict[str, str],
    analyses: dict[protocol.CellId, protocol.CellAnalysis],
) -> str:
    """Show spans on source, with related spans labeled by their origin cell.

    Escape non-ASCII text and tabs so alignment does not depend on terminal
    character widths. Protocol columns count UTF-16 units, not characters.
    """

    def display(text: str) -> str:
        return text.encode("unicode_escape").decode("ascii")

    def column(text: str, offset: int) -> int:
        encoded = text.encode("utf-16-le")
        assert 0 <= offset * 2 <= len(encoded)
        return len(display(encoded[: offset * 2].decode("utf-16-le")))

    annotations: dict[str, list[tuple[protocol.Range | None, str]]] = {
        cid: [
            (error.range, f"{error.severity}[{error.kind}]: {error.message}")
            for error in analyses[cid].diagnostics
        ]
        for cid in codes
    }
    for cid, analysis in analyses.items():
        for error in analysis.diagnostics:
            for related in error.related:
                annotations[related.cell_id].append(
                    (related.range, f"related[{cid}]: {related.message}")
                )

    rendered: list[str] = []
    for cid, source in codes.items():
        rendered.append(f"-- {cid} --")
        lines = source.split("\n")
        width = len(str(len(lines)))
        for where, _ in annotations[cid]:
            if where is not None:
                assert 0 <= where.start.line <= where.end.line < len(lines)
        for index, text in enumerate(lines):
            rendered.append(f"{index + 1:>{width}} | {display(text)}")
            for where, label in annotations[cid]:
                if (
                    where is None
                    or not where.start.line <= index <= where.end.line
                ):
                    continue
                start = (
                    column(text, where.start.character)
                    if index == where.start.line
                    else 0
                )
                end = (
                    column(text, where.end.character)
                    if index == where.end.line
                    else len(display(text))
                )
                assert start <= end
                marker = " " * start + "^" * max(end - start, 1)
                rendered.append(f"{' ' * width} | {marker} {label}")
        for where, label in annotations[cid]:
            if where is None:
                rendered.append(f"{' ' * width} = {label} (no range)")
    return "\n".join(rendered)


def test_refs_are_names_other_cells_define() -> None:
    analyses = analyze(
        {
            "a": "import marimo as mo\nprint(len(x))",
            "b": "x = 21",
            "c": "y = x * 2",
        }
    )
    assert analyses["a"].defs == ("mo",)
    assert analyses["a"].refs == ("x",)
    assert analyses["b"].defs == ("x",)
    assert analyses["b"].refs == ()
    assert analyses["c"].refs == ("x",)


def test_reusable_definition_follows_edits_and_document_order() -> None:
    analyzer = CellAnalyzer()
    factory = DocumentCell("factory", "def make():\n    return 1")
    widget = DocumentCell("widget", "class Widget:\n    default = make()")

    def findings(*cells: DocumentCell) -> tuple[protocol.CellDiagnostic, ...]:
        return analyzer(Document(cells, {}))[widget.id].diagnostics

    expected = protocol.CellDiagnostic(
        kind="reusable-definition",
        source="marimo",
        severity="information",
        message="This definition is importable when the notebook is saved as Python.",
        range=span(0, 6, 12),
        related=(),
    )
    assert findings(factory, widget) == (expected,)
    (demoted,) = findings(widget, factory)
    assert demoted.kind == "non-reusable-definition"
    assert demoted.severity == "hint"
    assert "make" in demoted.message
    assert findings(
        DocumentCell("factory", "make = lambda: 1", name="setup"), widget
    ) == (expected,)
    assert findings(factory, DocumentCell("widget", "value = make()")) == ()


def test_a_definition_other_cells_also_define_is_not_reusable() -> None:
    analyses = analyze(
        {"a": "def f():\n    return 1", "b": "def f():\n    return 2"}
    )
    for cid in ("a", "b"):
        (finding,) = analyses[cid].diagnostics
        assert finding.kind == "multiple-definitions"


def test_a_name_defined_twice_is_an_error_on_each_definer() -> None:
    codes = {
        "a": "s = '😀'; value = 1",
        "b": "y = 2\nvalue = y",
        "c": "result = value",
    }
    analyses = analyze(codes)
    assert analyses["b"].refs == ()
    assert analyses["c"].refs == ("value",)
    assert render_diagnostics(codes, analyses) == snapshot("""\
-- a --
1 | s = '\\U0001f600'; value = 1
  |                   ^^^^^ error[multiple-definitions]: Multiple cells define value
  |                   ^^^^^ related[a]: Defines value
  |                   ^^^^^ related[b]: Defines value
-- b --
1 | y = 2
2 | value = y
  | ^^^^^ error[multiple-definitions]: Multiple cells define value
  | ^^^^^ related[a]: Defines value
  | ^^^^^ related[b]: Defines value
-- c --
1 | result = value\
""")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("codes", "dependencies"),
    [
        (
            {
                "a": "x = z",
                "b": "y = x",
                "c": "z = y",
                "downstream": "result = y",
            },
            [
                ("a", "Depends on c through z"),
                ("b", "Depends on a through x"),
                ("c", "Depends on b through y"),
            ],
        ),
        (
            {"provider": "x = 1", "a": "del x; y = 1", "b": "z = x + y"},
            [("a", "Depends on b through x"), ("b", "Depends on a through y")],
        ),
    ],
)
def test_cycles_report_the_dependency_chain_on_every_participant(
    codes, dependencies, reverse
):
    if reverse:
        codes = dict(reversed(list(codes.items())))
    analyses = analyze(codes)
    expected = protocol.CellDiagnostic(
        kind="cycle-dependencies",
        message="This cell is in a cycle",
        source="marimo",
        severity="error",
        range=None,
        related=tuple(
            protocol.Related(cell_id=cid, range=None, message=message)
            for cid, message in dependencies
        ),
    )
    participants = {cid for cid, _ in dependencies}
    assert {cid: cell.diagnostics for cid, cell in analyses.items()} == {
        cid: (expected,) if cid in participants else () for cid in codes
    }


def test_cycles_and_multiple_definitions_are_reported_together() -> None:
    codes = {"a": "x, z = y, 0", "b": "y, z = x, 0"}
    assert render_diagnostics(codes, analyze(codes)) == snapshot("""\
-- a --
1 | x, z = y, 0
  |    ^ error[multiple-definitions]: Multiple cells define z
  |    ^ related[a]: Defines z
  |    ^ related[b]: Defines z
  = error[cycle-dependencies]: This cell is in a cycle (no range)
  = related[a]: Depends on b through y (no range)
  = related[b]: Depends on b through y (no range)
-- b --
1 | y, z = x, 0
  |    ^ error[multiple-definitions]: Multiple cells define z
  |    ^ related[a]: Defines z
  |    ^ related[b]: Defines z
  = error[cycle-dependencies]: This cell is in a cycle (no range)
  = related[a]: Depends on a through x (no range)
  = related[b]: Depends on a through x (no range)\
""")


def test_definition_ranges_cover_the_bound_name() -> None:
    codes = {
        "a": "def x():\n    pass",
        "b": "import numpy as x",
        "c": "for x in range(3):\n    def y():\n        x = 1",
    }
    assert render_diagnostics(codes, analyze(codes)) == snapshot("""\
-- a --
1 | def x():
  |     ^ error[multiple-definitions]: Multiple cells define x
  |     ^ related[a]: Defines x
  |     ^ related[b]: Defines x
  |     ^ related[c]: Defines x
2 |     pass
-- b --
1 | import numpy as x
  |                 ^ error[multiple-definitions]: Multiple cells define x
  |                 ^ related[a]: Defines x
  |                 ^ related[b]: Defines x
  |                 ^ related[c]: Defines x
-- c --
1 | for x in range(3):
  |     ^ error[multiple-definitions]: Multiple cells define x
  |     ^ related[a]: Defines x
  |     ^ related[b]: Defines x
  |     ^ related[c]: Defines x
2 |     def y():
3 |         x = 1\
""")


@pytest.mark.skipif(
    not DependencyManager.duckdb.has(), reason="Requires duckdb"
)
def test_sql_definition_has_no_source_range() -> None:
    codes = {"a": "x = 1", "b": "mo.sql('CREATE TABLE x (id INT)')"}
    assert render_diagnostics(codes, analyze(codes)) == snapshot("""\
-- a --
1 | x = 1
  | ^ error[multiple-definitions]: Multiple cells define x
  | ^ related[a]: Defines x
  | ^ related[b]: Defines x
-- b --
1 | mo.sql('CREATE TABLE x (id INT)')
  = error[multiple-definitions]: Multiple cells define x (no range)
  = related[a]: Defines x (no range)
  = related[b]: Defines x (no range)\
""")


def span(line: int, start: int, end: int) -> protocol.Range:
    return protocol.Range(
        start=protocol.Position(line=line, character=start),
        end=protocol.Position(line=line, character=end),
    )


@pytest.mark.skipif(
    not DependencyManager.duckdb.has(), reason="Requires duckdb"
)
def test_qualified_sql_definitions_only_conflict_with_the_same_table() -> None:
    analyses = analyze(
        {
            "a": 'mo.sql("CREATE TABLE finance.datalake.xx (id INT)")',
            "b": 'mo.sql("CREATE TABLE finance.information_layer.xx (id INT)")',
            "c": 'mo.sql("CREATE TABLE finance.datalake.xx (id INT)")',
        }
    )
    assert analyses["b"].diagnostics == ()
    for cid in ("a", "c"):
        (error,) = analyses[cid].diagnostics
        assert error.kind == "multiple-definitions"
        assert tuple(item.cell_id for item in error.related) == ("a", "c")
        assert error.range is None


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import xlib as x", span(0, 15, 16)),
        ("async def x():\n    pass", span(0, 10, 11)),
        ("s = '😀'; x = 1", span(0, 10, 11)),
        ("def f():\n    x = 1\nx = 2", span(2, 0, 1)),
        ("[x for x in ()]\nx = 2", span(1, 0, 1)),
        ("# \u2028é\nx = 2", span(1, 0, 1)),
    ],
)
def test_definition_ranges_use_shared_scope_and_token_handling(code, expected):
    analyses = analyze({"a": code, "b": "x = 0"})
    assert analyses["a"].diagnostics[0].range == expected


def test_syntax_errors_leave_the_cell_without_names() -> None:
    analyses = analyze({"a": "def (:", "b": "x = 1"})

    (error,) = analyses["a"].diagnostics
    assert error.kind == "invalid-syntax"
    assert error.source == "marimo"
    assert error.range is not None
    assert error.range.start.line == 0
    assert analyses["a"].defs == ()
    assert analyses["a"].refs == ()
    assert analyses["b"].diagnostics == ()


def test_positions_count_utf16_code_units() -> None:
    analyses = analyze({"a": "s = '😀'; def (:"})

    (error,) = analyses["a"].diagnostics
    assert error.range is not None
    # Python reports the error at `def`, code point 9. The emoji before it
    # is one code point but two UTF-16 units, so LSP sees it at 10.
    assert error.range.start.character == 10


def test_an_analyzer_kept_between_edits_matches_a_fresh_one() -> None:
    analyzer = CellAnalyzer()
    steps = [
        {"a": "x = 1", "b": "y = x"},
        {"a": "x = 1", "b": "y = x", "c": "x = 2"},
        {"a": "x = 1", "b": "y = x", "c": "z = y"},
        {"a": "x = 1", "b": "y = x\nw = z", "c": "z = y"},
        {"b": "y = x\nw = z", "c": "z = y"},
        {"b": "y = x\nw = z"},
        {"b": "def (:", "c": "z = y"},
    ]
    for codes in steps:
        assert analyzer(document_snapshot(codes)) == analyze(codes), codes


def test_analyzer_retries_after_an_unexpected_compiler_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analyzer = CellAnalyzer()
    analyzer(document_snapshot({"a": "x = 1"}))
    codes = {"a": "y = 2", "b": "z = y"}

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("compiler failed")

    with monkeypatch.context() as patch:
        patch.setattr("marimo._server.host.analysis.compile_cell", fail)
        with pytest.raises(RuntimeError, match="compiler failed"):
            analyzer(document_snapshot(codes))

    assert analyzer(document_snapshot(codes)) == analyze(codes)


async def test_host_analyzer_reports_each_revision_off_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    codes = {"a": "x = 1", "b": "y = x"}
    expected = analyze(codes)

    def blocked_compile(code: str, cell_id: CellId_t) -> CellImpl:
        loop.call_soon_threadsafe(started.set)
        if not release.wait(timeout=5):
            raise TimeoutError("the event loop did not release compilation")
        return compile_cell(code, cell_id)

    monkeypatch.setattr(
        "marimo._server.host.analysis.compile_cell", blocked_compile
    )
    analyzer = HostAnalyzer()
    reported = asyncio.create_task(analyzer.analyze(document_snapshot(codes)))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        # The loop must resume while compilation is still blocked.
        assert not reported.done()
    finally:
        release.set()
        result = await asyncio.wait_for(reported, timeout=5)

    assert result == expected


async def test_host_analyzer_raises_unexpected_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analyzer = HostAnalyzer()

    def fail(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("marimo._server.host.analysis.compile_cell", fail)
    with pytest.raises(RuntimeError, match="boom"):
        await analyzer.analyze(document_snapshot({"a": "x = 1"}))


def test_compilation_cache_uses_identity_and_exact_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compiler = Mock(wraps=compile_cell)
    monkeypatch.setattr("marimo._server.host.analysis.compile_cell", compiler)
    analyzer = CellAnalyzer()
    document = Document(
        [
            DocumentCell("a", "x = 1"),
            DocumentCell("b", "y = x"),
            DocumentCell("bad", "def (:"),
        ],
        {},
    )
    analyzer(document)
    assert compiler.call_count == 3

    # Names, configuration, and order are visible without recompiling code.
    document, _ = document.replace(
        [
            DocumentCell("b", "y = x", name="renamed"),
            DocumentCell("a", "x = 1"),
            DocumentCell("bad", "def (:"),
        ],
        {"width": "full"},
    )
    analyzer(document)
    assert compiler.call_count == 3

    # An unchanged cell loses its reference when its provider changes.
    document, _ = document.replace(
        [DocumentCell("a", "z = 1"), DocumentCell("b", "y = x")], {}
    )
    assert analyzer(document)[protocol.CellId("b")].refs == ()
    assert compiler.call_count == 4

    document, _ = document.replace([DocumentCell("b", "y = x")], {})
    analyzer(document)
    document, _ = document.replace(
        [DocumentCell("a", "z = 1"), DocumentCell("c", "y = x")], {}
    )
    analyzer(document)
    assert compiler.call_count == 6


def test_definition_ranges_are_located_once_per_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finder = Mock(wraps=find_definition_range)
    monkeypatch.setattr(
        "marimo._server.host.analysis.find_definition_range", finder
    )
    analyzer = CellAnalyzer()

    def located(code: str, other: str) -> protocol.Range | None:
        document = Document(
            [DocumentCell("f", code), DocumentCell("x", other)], {}
        )
        (finding,) = analyzer(document)[protocol.CellId("f")].diagnostics
        return finding.range

    sync = "def f():\n    return 1"
    assert located(sync, "x = 1") == span(0, 4, 5)
    assert located(sync, "x = 2") == span(0, 4, 5)
    assert finder.call_count == 1

    assert located("async def f():\n    return 1", "x = 2") == span(0, 10, 11)
    assert finder.call_count == 2


@pytest.mark.skipif(
    not DependencyManager.duckdb.has(), reason="Requires duckdb"
)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("provider", "consumer", "refs"),
    [
        ('mo.sql("CREATE TABLE t (id INT)")', "print(t)", ()),
        (
            'mo.sql("CREATE TABLE s.t (id INT)")',
            'mo.sql("SELECT * FROM s.t")',
            ("s.t",),
        ),
        (
            'mo.sql("CREATE TABLE s.t (id INT)")',
            'mo.sql("SELECT * FROM t")',
            ("s.t",),
        ),
        (
            'mo.sql("CREATE TABLE s.t (id INT)")',
            'mo.sql("SELECT * FROM other.t")',
            (),
        ),
        ("t = 1", 'mo.sql("SELECT * FROM t")', ("t",)),
    ],
)
def test_references_follow_runtime_language_semantics(
    provider, consumer, refs, reverse
):
    cells = [("provider", provider), ("consumer", consumer)]
    if reverse:
        cells.reverse()
    assert analyze(dict(cells))[protocol.CellId("consumer")].refs == refs


def test_formatting_refreshes_diagnostic_locations() -> None:
    analyzer = CellAnalyzer()
    before = DocumentCell(protocol.CellId("a"), "x=1")
    after = DocumentCell(protocol.CellId("a"), "# comment\n\nx = 1")
    other = DocumentCell(protocol.CellId("b"), "x = 2")
    assert before.code_fingerprint == after.code_fingerprint
    first = analyzer(Document([before, other], {}))[before.id].diagnostics[0]
    second = analyzer(Document([after, other], {}))[after.id].diagnostics[0]
    assert first.range is not None
    assert second.range is not None
    assert first.range.start.line == 0
    assert second.range.start.line == 2


def test_incremental_cycles_have_stable_diagnostic_order() -> None:
    analyzer = CellAnalyzer()
    analyzer(document_snapshot({"a": "x = y", "c": "del x", "d": "del x"}))
    codes = {"a": "x = y", "d": "del x", "e": "del x", "c": "del x"}
    assert analyzer(document_snapshot(codes)) == analyze(codes)


@pytest.mark.parametrize("size", [10, 500])
def test_edit_work_is_independent_of_unchanged_cell_count(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    analyzer = CellAnalyzer()
    codes = {str(i): f"x_{i} = {i}" for i in range(size)}
    analyzer(document_snapshot(codes))
    compiler = Mock(wraps=compile_cell)
    graph_type = type(analyzer._graph)
    register = graph_type.register_cell
    delete = graph_type.delete_cell
    registered: list[CellId_t] = []
    deleted: list[CellId_t] = []

    def track_register(
        graph: DirectedGraph, cell_id: CellId_t, cell: CellImpl
    ) -> None:
        registered.append(cell_id)
        return register(graph, cell_id, cell)

    def track_delete(graph: DirectedGraph, cell_id: CellId_t) -> set[CellId_t]:
        deleted.append(cell_id)
        return delete(graph, cell_id)

    monkeypatch.setattr("marimo._server.host.analysis.compile_cell", compiler)
    monkeypatch.setattr(graph_type, "register_cell", track_register)
    monkeypatch.setattr(graph_type, "delete_cell", track_delete)
    codes["0"] = "x_0 = -1"
    analyzer(document_snapshot(codes))
    assert (compiler.call_count, registered, deleted) == (1, ["0"], ["0"])
    compiler.reset_mock()
    registered.clear()
    deleted.clear()
    analyzer(document_snapshot(dict(reversed(list(codes.items())))))
    assert (compiler.call_count, registered, deleted) == (0, [], [])

    del codes["0"]
    analyzer(document_snapshot(codes))
    assert (compiler.call_count, registered, deleted) == (0, [], ["0"])
    codes["0"] = "x_0 = -1"
    deleted.clear()
    analyzer(document_snapshot(codes))
    assert (compiler.call_count, registered, deleted) == (1, ["0"], [])


def test_graph_update_failure_can_be_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analyzer = CellAnalyzer()
    analyzer(document_snapshot({"a": "x = 1", "b": "y = x"}))
    codes = {"a": "z = 1", "b": "y = z"}
    graph_type = type(analyzer._graph)
    original = graph_type.register_cell

    def fail_on_second_cell(
        graph: DirectedGraph, cell_id: CellId_t, cell: CellImpl
    ) -> None:
        if cell_id == "b":
            raise RuntimeError("graph update failed")
        return original(graph, cell_id, cell)

    with monkeypatch.context() as patch:
        patch.setattr(graph_type, "register_cell", fail_on_second_cell)
        with pytest.raises(RuntimeError, match="graph update failed"):
            analyzer(document_snapshot(codes))
    assert analyzer(document_snapshot(codes)) == analyze(codes)


def test_incremental_analysis_matches_rebuild_across_edits_and_deletions() -> (
    None
):
    rng = random.Random(8792)
    analyzer = CellAnalyzer()
    codes: dict[str, str] = {}
    choices = [
        "x = 1",
        "y = x",
        "x = y",
        "del x",
        "z = x + y",
        "def (:",
        "",
        "print(x)",
        "x, y = 1, 2",
    ]
    for step in range(500):
        cell_id = rng.choice("abcde")
        if rng.random() < 0.2:
            codes.pop(cell_id, None)
        else:
            codes[cell_id] = rng.choice(choices)
        document = document_snapshot(codes)
        assert analyzer(document) == CellAnalyzer()(document), (step, codes)
