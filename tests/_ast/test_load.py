# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import logging
import os
import textwrap
from pathlib import Path

import pytest

from marimo._ast import load
from marimo._ast.compiler import compile_cell
from marimo._ast.parse import MarimoFileError, NonMarimoPythonScriptError
from tests.performance import assert_call_budget

DIR_PATH = os.path.dirname(os.path.realpath(__file__))


def get_filepath(name: str) -> str:
    return os.path.join(DIR_PATH, f"codegen_data/{name}.py")


def test_filename_propagation_python(tmp_path):
    """Test that filename is propagated through Python deserialization."""
    notebook_path = tmp_path / "test_notebook.py"
    notebook_path.write_text(
        """import marimo
__generated_with = "0.1.0"
app = marimo.App()

@app.cell
def __():
    x = 1
    return x,
""",
        encoding="utf-8",
    )

    result = load.get_notebook_status(str(notebook_path))

    assert result.notebook is not None
    assert result.notebook.filename == str(notebook_path)


def test_filename_propagation_markdown(tmp_path):
    """Test that filename is propagated through Markdown deserialization."""
    notebook_path = tmp_path / "test_notebook.md"
    notebook_path.write_text(
        """# Test Notebook

```python {.marimo}
x = 1
```
""",
        encoding="utf-8",
    )

    result = load.get_notebook_status(str(notebook_path))

    assert result.notebook is not None
    assert result.notebook.filename == str(notebook_path)


def test_plain_markdown_status_is_invalid(tmp_path):
    """Plain markdown (no marimo cells/metadata) is not a marimo notebook."""
    notebook_path = tmp_path / "README.md"
    notebook_path.write_text(
        "# My Project\n\nJust prose with a ```python``` sample.\n",
        encoding="utf-8",
    )

    result = load.get_notebook_status(str(notebook_path))

    assert result.status == "invalid"


def test_plain_markdown_still_bootstraps_via_load_app(tmp_path):
    """`marimo edit README.md` must still open the prose, not an empty app."""
    notebook_path = tmp_path / "README.md"
    notebook_path.write_text("# My Project\n\nJust prose.\n", encoding="utf-8")

    app = load.load_app(str(notebook_path))

    assert app is not None
    assert len(list(app._cell_manager.cell_ids())) >= 1


@pytest.fixture
def unified_load():
    """Uses the new unified load_app path with deserialization."""
    return load.load_app


@pytest.fixture(params=["unified_load", "dynamic_load"])
def load_app(request):
    """Parametrized fixture to test both load paths."""
    return request.getfixturevalue(request.param)


class TestGetCodes:
    @staticmethod
    def test_get_codes(load_app) -> None:
        app = load_app(get_filepath("test_generate_filecontents"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == [
            "one",
            "two",
            "three",
            "four",
            "five",
        ]
        assert list(cell_manager.codes()) == [
            "import numpy as np",
            "x = 0\nxx = 1",
            "y = x + 1",
            "# comment\nz = np.array(x + y)",
            "# just a comment",
        ]

    @staticmethod
    def test_get_codes_async(load_app) -> None:
        app = load_app(get_filepath("test_generate_filecontents_async"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == [
            "one",
            "two",
            "three",
        ]
        assert list(cell_manager.codes()) == [
            "import numpy as np\nimport asyncio",
            "x = 0\nxx = 1\nawait asyncio.sleep(1)",
            "async def _():\n    await asyncio.sleep(x)",
        ]

    @staticmethod
    def test_get_codes_with_incorrect_args_rets(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_with_incorrect_args_rets"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == [
            "one",
            "two",
            "three",
            "four",
            "five",
        ]
        assert list(cell_manager.codes()) == [
            "import numpy as np",
            "x = 0\nxx = 1",
            "y = x + 1",
            "# comment\nz = np.array(x + y)",
            "# just a comment\n...",
        ]

    @staticmethod
    def test_get_codes_with_name_error(load_app) -> None:
        # name mo is not defined --- make sure this file is still parseable
        app = load_app(get_filepath("test_get_codes_with_name_error"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one"]
        assert list(cell_manager.codes()) == [
            "mo",
        ]

    @staticmethod
    def test_get_codes_multiline_fndef(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_multiline_fndef"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one"]
        assert list(cell_manager.codes()) == [
            "# comment\nx = 0 + a + b + c + d",
        ]

    @staticmethod
    def test_get_codes_messy(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_messy"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["__"]
        assert list(cell_manager.codes()) == [
            "# comment\n# another comment\n\n# yet another comment\n"
            + "x = 0 + a + b + c + d",
        ]

    @staticmethod
    def test_get_setup(load_app) -> None:
        app = load_app(get_filepath("test_get_setup"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["setup", "*fn"]
        assert list(cell_manager.codes()) == [
            "variable = 1",
            textwrap.dedent(
                """\
                def fn(x: int):
                    return x + variable"""
            ),
        ]

    @staticmethod
    def test_get_setup_blank(load_app) -> None:
        app = load_app(get_filepath("test_get_setup_blank"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["setup", "*fn"]
        assert list(cell_manager.codes()) == [
            "# Only comments\n# and a pass",
            textwrap.dedent(
                """\
                def fn(x: int):
                    return x + variable"""
            ),
        ]

    @staticmethod
    def test_get_codes_messy_toplevel(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_messy_toplevel"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["*fn", "wrapped"]
        assert list(cell_manager.codes()) == [
            "def fn(a,\n        b, #   hello,\n        c,    # again\n        d,) -> int:\n"
            + "    # comment\n    # another comment\n\n    # yet another comment\n"
            + "    return 0 + a + b + c + d",
            "",
        ]

    @staticmethod
    def test_get_codes_single_line_fn(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_single_line_fn"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one", "two"]
        assert list(cell_manager.codes()) == ["c = a + b; print(c); ", "..."]

    @staticmethod
    def test_get_codes_multiline_string(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_multiline_string"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one", "two"]
        assert list(cell_manager.codes()) == [
            'c = """\n  a, b"""; ',
            'd = """\na, b"""\n# comment',
        ]

    @staticmethod
    def test_get_codes_comment_after_sig(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_comment_after_sig"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one"]
        assert list(cell_manager.codes()) == ['print("hi")']

    @staticmethod
    def test_get_codes_empty(load_app) -> None:
        app = load_app(get_filepath("test_get_codes_empty"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one", "two", "three", "four"]
        assert [c.strip() for c in cell_manager.codes()] == ["", "", "", ""]

    @staticmethod
    def test_get_codes_syntax_error(load_app) -> None:
        app = load_app(
            get_filepath("test_generate_filecontents_with_syntax_error")
        )
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one", "two", "_", "_"]
        assert list(cell_manager.codes()) == [
            "import numpy as np",
            "_ error",
            "'all good'",
            '_ another_error\n_ and """another"""\n\n    \\t',
        ]

    @staticmethod
    def test_get_codes_app_with_only_comments(load_app) -> None:
        app = load_app(get_filepath("test_app_with_only_comments"))
        assert app is None

    @staticmethod
    def test_get_codes_non_marimo_python_script() -> None:
        with pytest.raises(
            NonMarimoPythonScriptError, match=r"is not a marimo notebook\."
        ):
            load.load_app(
                get_filepath("test_get_codes_non_marimo_python_script")
            )

    @staticmethod
    def test_import_alias() -> None:
        app = load.load_app(get_filepath("test_get_alias_import"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == ["one"]

    @staticmethod
    def test_get_codes_app_with_no_cells(load_app) -> None:
        app = load_app(get_filepath("test_app_with_no_cells"))
        assert app is not None
        app._cell_manager.ensure_one_cell()
        assert list(app._cell_manager.names()) == ["_"]
        assert list(app._cell_manager.codes()) == [""]

    @staticmethod
    def test_get_codes_toplevel(load_app) -> None:
        app = load_app(get_filepath("test_generate_filecontents_toplevel"))
        assert app is not None
        cell_manager = app._cell_manager
        assert list(cell_manager.names()) == [
            "setup",
            "_",
            "*addition",
            "*shadow_case",
            "_",
            "_",
            "*fun_that_uses_mo",
            "*fun_that_uses_another_but_out_of_order",
            "*fun_uses_file",
            "*fun_that_uses_another",
            "cell_with_ref_and_def",
            "_",
            "*ExampleClass",
            "*SubClass",
        ]

    @staticmethod
    def test_get_app_kwargs(load_app) -> None:
        app = load_app(get_filepath("test_get_app_kwargs"))
        assert app is not None
        assert app._filename.endswith("test_get_app_kwargs.py")
        assert app._config.layout_file == "layouts/layout.json"
        assert app._config.app_title == "title"
        assert app._config.auto_download == "html"

    @staticmethod
    def test_get_bad_kwargs(load_app, caplog) -> None:
        # Should be stderr since warn level
        with caplog.at_level(logging.WARNING):
            app = load_app(get_filepath("test_get_bad_kwargs"))
            assert app is not None

        # dynamic_load is a test utility, not used in production
        if load_app == load.load_app:
            assert len(caplog.records) == 2
            assert "fake_kwarg" in caplog.text
        else:
            # dynamic_load fallback
            assert len(caplog.records) == 1
        assert "kwarg_that_doesnt_exist" in caplog.text

    @staticmethod
    def test_get_app_with_decorator() -> None:
        app = load.load_app(get_filepath("test_with_decorator"))
        assert app is not None
        assert app._cell_manager.get_cell_data_by_name("wrap").cell.defs == {
            "wrap"
        }
        assert app._cell_manager.get_cell_data_by_name(
            "hundred"
        ).cell.defs == {"hundred"}
        from codegen_data.test_with_decorator import hundred

        assert hundred == 100


class TestGetStatus:
    @staticmethod
    @pytest.mark.parametrize(
        ("filename", "expected_status"),
        [
            # Valid marimo apps
            ("test_main", "valid"),
            ("test_generate_filecontents", "valid"),
            ("test_generate_filecontents_async", "valid"),
            ("test_generate_filecontents_async_long_signature", "valid"),
            ("test_generate_filecontents_single_cell", "valid"),
            ("test_generate_filecontents_toplevel", "valid"),
            ("test_generate_filecontents_toplevel_pytest", "valid"),
            ("test_get_codes_multiline_string", "valid"),
            ("test_get_codes_messy", "valid"),
            ("test_get_codes_single_line_fn", "valid"),
            ("test_get_codes_multiline_fndef", "valid"),
            ("test_get_codes_comment_after_sig", "valid"),
            ("test_get_codes_empty", "valid"),
            ("test_get_header_comments", "valid"),
            ("test_get_setup", "valid"),
            ("test_get_setup_blank", "valid"),
            ("test_generate_filecontents_shadowed_builtin", "valid"),
            ("test_generate_filecontents_unshadowed_builtin", "valid"),
            ("test_app_with_annotation_typing", "valid"),
            ("test_long_line_in_main", "valid"),
            ("test_with_decorator", "valid"),
            # Potentially confusing but valid
            ("test_get_codes_with_name_error", "valid"),  # runtime error
            ("test_syntax_errors", "valid"),  # runtime syntax errors
            # Broken signature, but fine otherwise
            ("test_get_codes_with_incorrect_args_rets", "valid"),
            # unparse cells
            ("test_generate_filecontents_with_syntax_error", "valid"),
            # Empty files
            ("test_empty", "empty"),
            # No cells
            ("test_app_with_only_comments", "empty"),
            # Invalid (not marimo apps)
            ("test_invalid", "invalid"),
            # Has errors (hard violations — potential data loss)
            ("test_get_codes_messy_toplevel", "has_errors"),
            ("test_get_header_comments_invalid", "has_errors"),
            # Unparsable
            (
                "test_get_codes_non_marimo_python_script",
                "invalid",
            ),  # not marimo
            # Soft violations only (auto-corrected on save)
            ("test_get_bad_kwargs", "has_warnings"),
            ("test_get_alias_import", "has_warnings"),  # alias import
            ("test_get_app_kwargs", "has_warnings"),  # missing version/guard
            (
                "test_app_with_no_cells",
                "has_warnings",
            ),  # missing version/guard
            # Empty files can still be opened.
            (
                "test_generate_filecontents_empty_with_config",
                "has_errors",
            ),  # no body
            ("test_generate_filecontents_empty", "has_errors"),  # no body
            # Invalid decorator order creates an error.
            ("test_decorators", "has_errors"),
            # A script that is not a marimo notebook, but uses marimo is
            # indeterminant, so throws an exception.
            ("test_non_marimo", "broken"),
        ],
    )
    def test_get_status(filename: str, expected_status: str) -> None:
        if expected_status == "broken":
            with pytest.raises((MarimoFileError, SyntaxError)):
                load.get_notebook_status(get_filepath(filename))
            return

        assert (
            load.get_notebook_status(get_filepath(filename)).status
            == expected_status
        )

    @staticmethod
    @pytest.mark.parametrize(
        ("filename", "expected_status"),
        [
            ("_test_not_parsable", "empty"),
            ("_test_parse_error_in_notebook", "has_errors"),
        ],
    )
    def test_get_status_with_parse_error(
        tmp_path: Path, filename: str, expected_status: str
    ) -> None:
        # Store intentionally invalid Python as text to avoid CodeQL parse warnings.
        fixture = Path(f"{get_filepath(filename)}.txt")
        filepath = tmp_path / fixture.stem
        filepath.write_bytes(fixture.read_bytes())

        result = load.get_notebook_status(str(filepath))
        assert result.status == expected_status


def test_extensionless_marimo_notebook(tmp_path):
    """A marimo notebook without a file extension still parses.

    Slurm executes sbatch scripts from a spooled, extensionless copy of the
    submitted file.
    """
    spool_path = tmp_path / "slurm_script"
    spool_path.write_text(
        """import marimo

__generated_with = "0.23.16"
app = marimo.App()


@app.cell
def _():
    x = 1
    return (x,)


if __name__ == "__main__":
    app.run()
""",
        encoding="utf-8",
    )

    result = load.get_notebook_status(str(spool_path))

    assert result.status == "valid"
    assert result.notebook is not None
    assert len(result.notebook.cells) == 1


def test_extensionless_non_marimo_file_still_rejected(tmp_path):
    """The extensionless fallback only applies to marimo notebooks."""
    path = tmp_path / "some_script"
    path.write_text("print('not a notebook')\n", encoding="utf-8")

    with pytest.raises(ValueError, match="No notebook serializer"):
        load.get_notebook_status(str(path))


_SOURCES = textwrap.dedent(
    '''
    import marimo

    app = marimo.App()

    with app.setup:
        import math


    @app.function
    def double(x):
        return 2 * x


    @app.cell(hide_code=True)
    def named():
        y = double(math.pi)
        return (y,)


    app._unparsable_cell(
        r"""
        z = (
        """,
        name="broken"
    )
    '''
)


def test_source_cells_identify_cells_as_a_loaded_app_does(tmp_path) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(_SOURCES, encoding="utf-8")
    notebook = load.read_notebook(path)
    assert notebook is not None

    cells = load.source_cells(notebook)

    assert [(cell.id, cell.name) for cell in cells] == [
        ("setup", "setup"),
        ("Hbol", "*double"),
        ("MJUe", "named"),
        ("vblA", "broken"),
    ]
    assert cells[2].config.hide_code
    assert cells[3].code == "z = ("
    app = load.load_app(path)
    assert app is not None
    assert [
        (data.cell_id, data.code, data.name, data.config)
        for data in app._cell_manager.cell_data()
    ] == [(cell.id, cell.code, cell.name, cell.config) for cell in cells]


def test_notebook_code_matches_registered_code(tmp_path) -> None:
    path = tmp_path / "notebook.py"
    # Compilation normalizes non-breaking spaces only when it succeeds.
    source = _SOURCES.replace("2 * x", 'x + "a\u00a0b"')
    source += '\n@app.function\ndef repeated(a, a):\n    return "a\u00a0b"\n'
    path.write_text(source, encoding="utf-8")
    notebook = load.read_notebook(path)
    app = load.load_app(path)
    assert notebook is not None
    assert app is not None
    with assert_call_budget({compile_cell: 2}):
        assert load.notebook_code(notebook) == "".join(
            app._cell_manager.codes()
        )


def test_a_cell_that_does_not_compile_keeps_its_source_name(tmp_path) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        textwrap.dedent(
            """
            import marimo

            app = marimo.App()


            @app.function
            def repeated(a, a):
                return a
            """
        ),
        encoding="utf-8",
    )
    notebook = load.read_notebook(path)
    assert notebook is not None

    app = load.load_notebook_ir(notebook)

    [data] = app._cell_manager.cell_data()
    [cell] = load.source_cells(notebook)
    assert data.cell is None
    assert (
        (data.cell_id, data.name)
        == (cell.id, cell.name)
        == ("Hbol", "*repeated")
    )


def test_ids_continue_after_the_loaded_cells(tmp_path) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(_SOURCES, encoding="utf-8")
    app = load.load_app(path)
    assert app is not None

    assert app._cell_manager.create_cell_id() == "bkHC"
