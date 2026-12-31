# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from textwrap import dedent

import pytest

from marimo import __version__
from marimo._ast.cell import CellImpl
from marimo._convert.converters import MarimoConvert
from marimo._convert.script import (
    UnsupportedAsyncCodeError,
    _header_for_script,
    convert_from_ir_to_script,
)
from marimo._export.exporter import export_markdown, export_script
from marimo._export.requests import (
    MarkdownExportRequest,
    ScriptExportRequest,
)
from marimo._runtime.runner import by_refs
from marimo._schemas.export_options import MarkdownExportOptions
from marimo._schemas.serialization import (
    AppInstantiation,
    CellDef,
    NotebookSerialization,
)
from tests.mocks import snapshotter
from tests.performance import assert_call_budget

snapshot = snapshotter(__file__)


def _notebook(*codes: str) -> NotebookSerialization:
    return NotebookSerialization(
        app=AppInstantiation(),
        cells=[CellDef(code=code, name="_") for code in codes],
    )


@pytest.mark.parametrize(
    "codes",
    [
        ("import asyncio\nawait asyncio.sleep(0)\nx = 1", "y = x + 1"),
        ("x = 1", "import asyncio\nawait asyncio.sleep(x)"),
        ("y = (", "import asyncio\nawait asyncio.sleep(0)"),
    ],
    ids=["async-ancestor", "async-leaf", "async-beside-unparsable"],
)
def test_script_export_rejects_async_cells(codes: tuple[str, ...]) -> None:
    with pytest.raises(UnsupportedAsyncCodeError):
        convert_from_ir_to_script(_notebook(*codes))


def test_script_export_allows_async_function_definitions() -> None:
    script = convert_from_ir_to_script(
        _notebook("async def f():\n    return 1", "g = f")
    )
    assert "async def f()" in script


@pytest.mark.parametrize("size", [10, 500])
def test_script_export_checks_async_without_ancestor_walks(size: int) -> None:
    codes = ["x_0 = 0"] + [f"x_{i} = x_{i - 1} + 1" for i in range(1, size)]
    with assert_call_budget(
        {by_refs._get_ancestors: 0, CellImpl.is_coroutine: size}
    ):
        convert_from_ir_to_script(_notebook(*codes))


def test_script_export_skips_disabled_cells_and_descendants(
    capsys: pytest.CaptureFixture[str],
) -> None:
    marimo_py = dedent("""\
        import marimo

        app = marimo.App()

        with app.setup:
            print("setup ran")


        @app.cell(disabled=True)
        def _():
            base = 10
            print("disabled ran")
            return (base,)


        @app.cell
        def _(base):
            print("child ran", base * 2)
            return


        @app.cell(disabled=True)
        def _():
            print("disabled leaf ran")
            return


        @app.cell
        def _():
            print("independent ran")
            return
    """)
    script = convert_from_ir_to_script(MarimoConvert.from_py(marimo_py).ir)

    exec(script, {})

    assert capsys.readouterr().out.splitlines() == [
        "setup ran",
        "independent ran",
    ]


def test_basic_marimo_example_jupytext_compatibility():
    """Test a basic marimo example that matches what jupytext would generate."""
    # This is the exact content from the jupytext PR test file
    marimo_script = dedent('''
        import marimo

        __generated_with = "0.15.2"
        app = marimo.App(width="medium")


        @app.cell(hide_code=True)
        def _(mo):
            mo.md(r"""This is a simple marimo notebook""")
            return


        @app.cell
        def _():
            x = 1
            return (x,)


        @app.cell
        def _(x):
            y = x+1
            y
            return


        @app.cell
        def _():
            import marimo as mo
            return (mo,)


        if __name__ == "__main__":
            app.run()
    ''').strip()

    # Snapshot the original marimo script
    snapshot("basic_marimo_example.py.txt", marimo_script)

    # Test conversion to markdown (now works without file existing)
    converted_to_md = MarimoConvert.from_py(marimo_script).to_markdown(
        filename="Test Notebook.py"
    )
    snapshot("basic_marimo_example_to_md.txt", converted_to_md)

    # Test conversion back from markdown to marimo
    converted_back = MarimoConvert.from_md(converted_to_md).to_py()
    snapshot("basic_marimo_example_roundtrip.py.txt", converted_back)


def test_from_py_ir_can_be_exported_without_filename_fixup() -> None:
    source = "import marimo\napp = marimo.App()\n"

    ir = MarimoConvert.from_py(source).to_ir()
    script = export_script(ScriptExportRequest(notebook=ir))
    markdown = export_markdown(
        MarkdownExportRequest(
            notebook=ir,
            options=MarkdownExportOptions(),
        )
    )

    assert ir.filename == "notebook.py"
    assert script.download_filename == "notebook.script.py"
    assert markdown.download_filename == "notebook.md"


def test_from_empty_py_ir_has_exportable_default_filename() -> None:
    ir = MarimoConvert.from_py("").to_ir()

    assert ir.filename == "notebook.py"


def test_unparsable_cell_with_escaped_quotes():
    """Test an unparsable cell with escaped quotes."""
    marimo_script = dedent(rf'''
        import marimo

        __generated_with = "{__version__}"
        app = marimo.App()


        app._unparsable_cell(
            r"""
            return
            """,
            name="_"
        )


        app._unparsable_cell(
            r"""
            # Single quote string
            x = "hello \"world\"
            x.
            """,
            name="_"
        )


        app._unparsable_cell(
            r"""
            # Triple quote string
            x = "hello \"\"\"world\"\"\""
            x.
            """,
            name="_"
        )


        app._unparsable_cell(
            r"""
            # Triple quote string with other slashes
            x = "hello \"\"\"world\"\"\"
            path = "C:\\Users\\test"
            x.
            """,
            name="_"
        )


        if __name__ == "__main__":
            app.run()
    ''')[1:]

    def identity(x: str) -> str:
        return MarimoConvert.from_py(x).to_py()

    expected = marimo_script.replace('    name="_"\n', '    name="_",\n')
    assert identity(marimo_script) == expected
    assert identity(identity(marimo_script)) == expected
    assert identity(identity(identity(marimo_script))) == expected
    snapshot(
        "unparsable_cell_with_escaped_quotes.py.txt", identity(marimo_script)
    )


def test_inline_deps_preserved_in_script_export() -> None:
    """PEP 723 inline deps in Python notebooks are preserved when exporting to script."""
    marimo_py = dedent("""\
        # /// script
        # requires-python = ">=3.11"
        # dependencies = [
        #     "pandas",
        # ]
        # ///

        import marimo

        __generated_with = "0.0.0"
        app = marimo.App()


        @app.cell
        def _():
            import pandas as pd
            return (pd,)


        if __name__ == "__main__":
            app.run()
    """)

    ir = MarimoConvert.from_py(marimo_py).ir
    header = _header_for_script(ir)
    assert "# /// script" in header
    assert "pandas" in header


def test_inline_deps_preserved_via_markdown_roundtrip() -> None:
    """PEP 723 inline deps survive Python → markdown → script conversion."""
    marimo_py = dedent("""\
        # /// script
        # requires-python = ">=3.11"
        # dependencies = [
        #     "pandas",
        # ]
        # ///

        import marimo

        __generated_with = "0.0.0"
        app = marimo.App()


        @app.cell
        def _():
            import pandas as pd
            return (pd,)


        if __name__ == "__main__":
            app.run()
    """)

    # Python → markdown
    md = MarimoConvert.from_py(marimo_py).to_markdown()

    # markdown → script IR
    ir = MarimoConvert.from_md(md).ir
    header = _header_for_script(ir)
    assert "# /// script" in header
    assert "pandas" in header
