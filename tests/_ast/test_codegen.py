# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import json
import sys
import warnings
from functools import partial
from inspect import cleandoc
from pathlib import Path
from runpy import run_path
from textwrap import dedent
from typing import Any
from unittest.mock import patch

import codegen_data.test_main as mod
import pytest
from inline_snapshot import snapshot

from marimo import __version__
from marimo._ast import codegen, compiler, load
from marimo._ast.app import App, InternalApp
from marimo._ast.app_config import _AppConfig
from marimo._ast.cell import CellConfig
from marimo._ast.names import SETUP_CELL_NAME, is_internal_cell_name
from marimo._schemas.notebook import NotebookV1
from tests.performance import isolated_caches

compile_cell = partial(compiler.compile_cell, cell_id="0")

DIR_PATH = Path(__file__).parent


def get_expected_filecontents(name: str) -> str:
    contents = get_filepath(name).read_text()
    lines = contents.split("\n")
    break_index = None
    for i, line in enumerate(lines):
        if line.startswith("__generated_with"):
            break_index = i
            break
    assert break_index is not None
    return "\n".join(
        lines[:break_index]
        + [f'__generated_with = "{__version__}"']
        + lines[break_index + 1 :]
    )


def get_filepath(name: str) -> Path:
    return Path(DIR_PATH) / f"codegen_data/{name}.py"


def sanitized_version(output: str) -> str:
    return output.replace(__version__, "0.0.0")


def wrap_generate_filecontents(
    codes: list[str],
    names: list[str] | None = None,
    cell_configs: list[CellConfig] | None = None,
    **kwargs: Any,
) -> str:
    """
    Wraps codegen.generate_filecontents to make the
    cell_configs argument optional."""
    if cell_configs is None:
        cell_configs = [CellConfig() for _ in range(len(codes))]
    if names is None:
        names = ["_" for _ in range(len(codes))]
    filecontents = codegen.generate_filecontents(
        codes, names, cell_configs=cell_configs, **kwargs
    )
    # leading spaces should be removed too
    assert filecontents.lstrip() == filecontents
    return filecontents


async def get_idempotent_marimo_source(name: str) -> str:
    from marimo._utils.formatter import Formatter

    path = get_filepath(name)
    app = load.load_app(str(path))
    header_comments = codegen.get_header_comments(path)
    generated_contents = codegen.generate_filecontents(
        codes=list(app._cell_manager.codes()),
        names=list(app._cell_manager.names()),
        cell_configs=list(app._cell_manager.configs()),
        config=app._config,
        header_comments=header_comments,
    )
    generated_contents = sanitized_version(generated_contents)

    python_source = sanitized_version(path.read_text())

    formatted = await Formatter(codegen.MAX_LINE_LENGTH).format(
        {"source": python_source, "generated": generated_contents}
    )

    assert formatted["source"] == formatted["generated"]
    return formatted["generated"]


class TestGeneration:
    @staticmethod
    def test_unparsable_cell_name_is_not_an_importable_binding() -> None:
        contents = wrap_generate_filecontents(
            ["x =", "def f():\n    return x"], ["x", "_"]
        )
        assert "app._unparsable_cell(" in contents
        assert "@app.cell" in contents
        assert "@app.function" not in contents

    @staticmethod
    def test_generate_filecontents_empty() -> None:
        contents = wrap_generate_filecontents([], [])
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_empty"
        )

    @staticmethod
    def test_definition_ending_in_a_line_continuation_is_saved() -> None:
        code = "def one():\n    return 1 \\\n\n"
        contents = wrap_generate_filecontents([code], ["_"])
        ast.parse(contents)
        assert "return 1 \\" in contents

    @staticmethod
    def test_generate_filecontents_empty_with_config() -> None:
        config = _AppConfig(
            app_title="test_title", width="full", css_file=r"a\b.css"
        )
        contents = wrap_generate_filecontents([], [], config=config)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_empty_with_config"
        )

    @staticmethod
    def test_generate_filecontents() -> None:
        cell_one = "import numpy as np"
        cell_two = "x = 0\nxx = 1"
        cell_three = "y = x + 1"
        cell_four = "# comment\nz = np.array(x + y)"
        cell_five = "# just a comment"
        codes = [cell_one, cell_two, cell_three, cell_four, cell_five]
        names = ["one", "two", "three", "four", "five"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents"
        )

    @staticmethod
    def test_generate_filecontents_async() -> None:
        cell_one = "import numpy as np\nimport asyncio"
        cell_two = "x = 0\nxx = 1\nawait asyncio.sleep(1)"
        cell_three = "async def _():\n    await asyncio.sleep(x)"
        codes = [cell_one, cell_two, cell_three]
        names = ["one", "two", "three"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_async"
        )

    @staticmethod
    def test_generate_filecontents_async_long_signature() -> None:
        cell_one = cleandoc(
            """
            (
                client,
                get_calculation_trigger,
                get_components_configuration,
                get_conditions_state,
            ) = (1, 1, 1, 1)
            """
        )
        cell_two = cleandoc(
            """
            _conditions = [c for c in get_conditions_state().values()]
            _configuration = get_components_configuration()

            _configuration_conditions_list = {
                "configuration": _configuration,
                "condition": _conditions,
            }

            _trigger = get_calculation_trigger()

            async for data_point in client("test", "ws://localhost:8000"):
                print(data_point)
            data_point
            """
        )
        codes = [cell_one, cell_two]
        names = ["one", "two"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_async_long_signature"
        )

    @staticmethod
    def test_generate_filecontents_single_cell() -> None:
        cell_one = "import numpy as np"
        codes = [cell_one]
        names = ["one"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_single_cell"
        )

    @staticmethod
    def test_generate_filecontents_with_syntax_error() -> None:
        cell_one = "import numpy as np"
        cell_two = "_ error"
        cell_three = "'all good'"
        cell_four = '_ another_error\n_ and """another"""\n\n    \\t'
        codes = [cell_one, cell_two, cell_three, cell_four]
        names = ["one", "two", "__", "__"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_with_syntax_error"
        )

    @staticmethod
    def test_generate_unparsable_cell() -> None:
        code = "    error\n\\t"
        raw = codegen.generate_unparsable_cell(code, None, CellConfig())
        stringified = eval("\n".join(raw.split("\n")[1:5])).split("\n")
        # first line empty
        assert not stringified[0]
        # leading 4 spaces followed by source line
        assert stringified[1] == " " * 4 + "    error"
        # leading 4 spaces followed by source line
        assert stringified[2] == " " * 4 + "\\t"
        # leading 4 spaces followed by nothing
        assert stringified[3] == " " * 4

    @staticmethod
    def test_generate_unparsable_cell_with_await() -> None:
        code = "    await error\n\\t"
        raw = codegen.generate_unparsable_cell(code, None, CellConfig())
        stringified = eval("\n".join(raw.split("\n")[1:5])).split("\n")
        # first line empty
        assert not stringified[0]
        # leading 4 spaces followed by source line
        assert stringified[1] == " " * 4 + "    await error"
        # leading 4 spaces followed by source line
        assert stringified[2] == " " * 4 + "\\t"
        # leading 4 spaces followed by nothing
        assert stringified[3] == " " * 4

    @staticmethod
    def test_generate_unparsable_cell_with_config() -> None:
        """Test that generate_unparsable_cell works with non-default CellConfig."""
        code = 'mo.md("markdown in marimo")'
        config = CellConfig(hide_code=True)

        # This should not raise AttributeError
        raw = codegen.generate_unparsable_cell(code, None, config)

        # Verify the config is included in the output
        assert "hide_code=True" in raw
        # Verify the code is properly included (raw string for code without triple quotes)
        assert 'mo.md("markdown in marimo")' in raw

    @staticmethod
    def test_generate_unparsable_cell_snapshots() -> None:
        def generate(
            code: str,
            name: str | None = None,
            config: CellConfig | None = None,
        ) -> str:
            result = codegen.generate_unparsable_cell(
                code, name, config or CellConfig()
            )
            # Make sure it's valid Python
            ast.parse(result)
            return result

        # Simple code without special characters
        assert generate("x = 1") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = 1
    """
)\
'''
        )

        # Code with a name
        assert generate("x = 1", "my_cell", CellConfig()) == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = 1
    """,
    name="my_cell",
)\
'''
        )

        # Code with escaped quotes (no triple quotes)
        assert generate('x = "hello \\"world\\""') == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = "hello \\"world\\""
    """
)\
'''
        )

        # Code with triple quotes - should use escaped string format
        assert generate('x = """hello"""') == snapshot(
            '''\
app._unparsable_cell(
    """
    x = \\"\\"\\"hello\\"\\"\\"
    """
)\
'''
        )

        # Code with backslashes (no triple quotes) - raw string preserves them
        assert generate("path = 'C:\\\\Users\\\\test'") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    path = 'C:\\\\Users\\\\test'
    """
)\
'''
        )

        # Code with backslashes AND triple quotes - escaped string format
        assert generate('path = """C:\\Users\\test"""') == snapshot(
            '''\
app._unparsable_cell(
    """
    path = \\"\\"\\"C:\\\\Users\\\\test\\"\\"\\"
    """
)\
'''
        )

        # Code with all config options
        assert generate(
            "x = 1",
            "named_cell",
            CellConfig(
                disabled=True, hide_code=True, column=1, expand_output=True
            ),
        ) == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = 1
    """,
    column=1,
    disabled=True,
    hide_code=True,
    expand_output=True,
    name="named_cell",
)\
'''
        )

        # Multiline code
        assert generate("x = 1\ny = 2\nz = x + y") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = 1
    y = 2
    z = x + y
    """
)\
'''
        )

        # Code with newlines and indentation
        assert generate("def foo():\n    return 1\n") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    def foo():
        return 1

    """
)\
'''
        )

        # Empty code
        assert generate("") == snapshot(
            '''\
app._unparsable_cell(
    r"""

    """
)\
'''
        )

        # Code with only whitespace
        assert generate("    ") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    \n\
    """
)\
'''
        )

        # Code with tabs
        assert generate("x = 1\n\ty = 2") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = 1
    	y = 2
    """
)\
'''  # ruff: ignore[mixed-spaces-and-tabs]
        )

        # Code with syntax error (common use case)
        assert generate("return\nx.") == snapshot(
            '''\
app._unparsable_cell(
    r"""
    return
    x.
    """
)\
'''
        )

        # Code with unicode characters
        assert generate('x = "héllo wörld 🎉"') == snapshot(
            '''\
app._unparsable_cell(
    r"""
    x = "héllo wörld 🎉"
    """
)\
'''
        )

        # Edge cases that may produce invalid Python
        assert generate('x = 1\n"""') == snapshot(
            '''\
app._unparsable_cell(
    """
    x = 1
    \\"\\"\\"
    """
)\
'''
        )

        assert generate('""")') == snapshot(
            '''\
app._unparsable_cell(
    """
    \\"\\"\\")
    """
)\
'''
        )

        assert generate('app._unparsable_cell(r"""code""")') == snapshot(
            '''\
app._unparsable_cell(
    """
    app._unparsable_cell(r\\"\\"\\"code\\"\\"\\")
    """
)\
'''
        )

    @staticmethod
    def test_long_line_in_main() -> None:
        cell_one = "\n".join(
            [
                "i_am_a_very_long_name = 0",
                "i_am_another_very_long_name = 0",
                "yet_another_very_long_name = 0",
            ]
        )
        cell_two = (
            "z = i_am_a_very_long_name + "
            + "i_am_another_very_long_name + "
            + "yet_another_very_long_name"
        )
        contents = wrap_generate_filecontents(
            [cell_one, cell_two], ["one", "two"]
        )
        assert contents == get_expected_filecontents("test_long_line_in_main")

    @staticmethod
    def test_generate_filecontents_unshadowed_builtin() -> None:
        cell_one = "type"
        codes = [cell_one]
        names = ["one"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_unshadowed_builtin"
        )

    @staticmethod
    def test_generate_filecontents_shadowed_builtin() -> None:
        cell_one = "type = 1"
        cell_two = "type"
        codes = [cell_one, cell_two]
        names = ["one", "two"]
        contents = wrap_generate_filecontents(codes, names)
        assert contents == get_expected_filecontents(
            "test_generate_filecontents_shadowed_builtin"
        )

    @staticmethod
    def test_generate_filecontents_duplicate_definitions() -> None:
        """Test that duplicate top-level definitions don't cause KeyError during codegen."""
        cell_one = "def Two(): return 2"
        cell_two = "def Two(): return 'two'"
        codes = [cell_one, cell_two]
        names = ["one", "two"]
        # This should not raise a KeyError during TopLevelExtraction
        # (duplicate validation happens at app.run(), not during codegen)
        contents = wrap_generate_filecontents(codes, names)
        # Should successfully generate file contents
        assert "import marimo" in contents
        assert contents is not None

    def test_with_second_type_noop(self) -> None:
        referring = "x = 1; x: int = 0"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x + 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", variable_data=ref_vars)
        expected = "\n".join(
            [
                "@app.cell",
                "def foo(x):",
                "    z = x + 0",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_with_types(self) -> None:
        referring = "x: int = 0"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x + 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", variable_data=ref_vars)
        expected = "\n".join(
            [
                "@app.cell",
                "def foo(x: int):",
                "    z = x + 0",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_with_toplevel_types(self) -> None:
        referring = "x: T = 1"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z: T = x + 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(
            cell, "foo", allowed_refs={"T"}, variable_data=ref_vars
        )
        expected = "\n".join(
            [
                "@app.cell",
                "def foo(x: T):",
                "    z: T = x + 0",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_with_string_types(self) -> None:
        referring = 'x: "int" = 0'
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x + 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", variable_data=ref_vars)
        expected = "\n".join(
            [
                "@app.cell",
                'def foo(x: "int"):',
                "    z = x + 0",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_with_nested_string_types(self) -> None:
        referring = '''x: "TT[\\"i\\"]" = 0; A:"""
        a new line type"""'''
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x + 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", variable_data=ref_vars)
        expected = "\n".join(
            [
                "@app.cell",
                "def foo(x: 'TT[\"i\"]'):",
                "    z = x + 0",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_with_unknown_types(self) -> None:
        referring = "x: something = 0"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x + 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", variable_data=ref_vars)
        expected = "\n".join(
            [
                "@app.cell",
                'def foo(x: "something"):',
                "    z = x + 0",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_literal_quote_standardization(self) -> None:
        """Test that Literal type annotations are standardized to double quotes.

        Regression test for https://github.com/marimo-team/marimo/issues/6446
        """
        # Test that single quotes in Literal are standardized to double quotes
        referring = "x: Literal['foo', 'bar'] = 'foo'"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(
            cell, "foo", allowed_refs={"Literal"}, variable_data=ref_vars
        )
        expected = "\n".join(
            [
                "@app.cell",
                'def foo(x: Literal["foo", "bar"]):',
                "    z = x",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_quote_standardization_edge_cases(self) -> None:
        """Test edge cases for quote standardization in type annotations."""
        # Test mixed quotes where double quotes are preserved
        referring = 'x: Literal["foo", \'bar\'] = "foo"'
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(
            cell, "foo", allowed_refs={"Literal"}, variable_data=ref_vars
        )
        expected = "\n".join(
            [
                "@app.cell",
                'def foo(x: Literal["foo", "bar"]):',
                "    z = x",
                "    return (z,)",
            ]
        )
        assert fndef == expected

        # Test nested quotes that should remain single due to containing double quotes
        referring = "x: Literal['say \"hello\"'] = 'say \"hello\"'"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(
            cell, "foo", allowed_refs={"Literal"}, variable_data=ref_vars
        )
        expected = "\n".join(
            [
                "@app.cell",
                "def foo(x: Literal['say \"hello\"']):",
                "    z = x",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_quote_nested_edge_cases(self) -> None:
        """Test edge cases for quote standardization in type annotations."""
        # Test mixed quotes where double quotes are preserved
        referring = 'x: tuple[tuple[Literal["foo", \'bar\']]] = "((foo,),)"'
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(
            cell, "foo", allowed_refs={"tuple"}, variable_data=ref_vars
        )
        expected = "\n".join(
            [
                "@app.cell",
                'def foo(x: "tuple[tuple[Literal[\\"foo\\", \\"bar\\"]]]"):',
                "    z = x",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_quote_nested_esscaped_edge_cases(self) -> None:
        referring = "x: Literal['say \"hello\"'] = 'say \"hello\"'"
        ref_vars = compile_cell(referring).init_variable_data

        code = "z = x"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(
            cell, "foo", allowed_refs=set(), variable_data=ref_vars
        )
        expected = "\n".join(
            [
                "@app.cell",
                'def foo(x: "Literal[\'say \\"hello\\"\']"):',
                "    z = x",
                "    return (z,)",
            ]
        )
        assert fndef == expected

    def test_safe_serialize_cell_handles_syntax_error(self) -> None:
        """Invalid serialized output stays recoverable on cache hits."""
        with (
            isolated_caches(codegen._validate_serialized_cell),
            patch(
                "marimo._ast.codegen.ast_parse",
                side_effect=SyntaxError("Mock syntax error"),
            ) as mock_ast_parse,
            patch("marimo._ast.codegen.LOGGER.warning") as mock_warning,
        ):
            for _ in range(2):
                result = wrap_generate_filecontents(["x = 1"], ["test_cell"])
                assert "x = 1" in result
                assert "app._unparsable_cell" in result
                assert "test_cell" in result
            mock_ast_parse.assert_called_once()
            warning_message = mock_warning.call_args[0][0]
            assert "falling back to unparsable cell" in warning_message
            assert "test_cell" in warning_message

    @staticmethod
    def test_generate_app_constructor_with_auto_download() -> None:
        config = _AppConfig(
            width="full",
            app_title="Test App",
            css_file="custom.css",
            auto_download=["html", "markdown"],
        )
        result = codegen.generate_app_constructor(config)
        expected = (
            "app = marimo.App(\n"
            '    width="full",\n'
            '    app_title="Test App",\n'
            '    css_file="custom.css",\n'
            '    auto_download=["html", "markdown"],\n'
            ")"
        )
        assert result == expected

    @staticmethod
    def test_generate_app_constructor_with_empty_auto_download() -> None:
        config = _AppConfig(auto_download=[])
        result = codegen.generate_app_constructor(config)
        assert result == "app = marimo.App()"

    @staticmethod
    def test_generate_app_constructor_with_single_auto_download() -> None:
        config = _AppConfig(auto_download=["html"])
        result = codegen.generate_app_constructor(config)
        assert result == 'app = marimo.App(auto_download=["html"])'

    @staticmethod
    @pytest.mark.parametrize(
        "title",
        ['He said "hi"', "it's", "both \"double\" and 'single'", "two\nlines"],
    )
    def test_generate_app_constructor_quotes_strings(title: str) -> None:
        result = codegen.generate_app_constructor(_AppConfig(app_title=title))
        (call,) = ast.parse(result).body
        assert isinstance(call, ast.Assign)
        assert isinstance(call.value, ast.Call)
        (keyword,) = call.value.keywords
        assert keyword.arg == "app_title"
        assert ast.literal_eval(keyword.value) == title

    @staticmethod
    def test_generate_app_constructor_prefers_double_quotes() -> None:
        config = _AppConfig(app_title="plain", css_file=r"a\b.css")
        result = codegen.generate_app_constructor(config)
        assert result == (
            'app = marimo.App(app_title="plain", css_file="a\\\\b.css")'
        )

    @staticmethod
    def test_generate_file_contents_overwrite_default_cell_names() -> None:
        contents = wrap_generate_filecontents(
            ["import numpy as np", "x = 0", "y = x + 1"],
            ["is_named", "__", "__"],
        )
        # __9 and __10 are overwritten by the default names
        assert "is_named" in contents
        assert "def _" in contents
        assert "def __" not in contents

    @staticmethod
    async def test_generate_filecontents_toplevel() -> None:
        source = await get_idempotent_marimo_source(
            "test_generate_filecontents_toplevel"
        )
        assert "import marimo" in source
        split = source.split("import marimo")
        # The default one, the as mo in top level, in as mo in cell
        assert len(split) == 3

    @staticmethod
    async def test_generate_filecontents_toplevel_pytest() -> None:
        source = await get_idempotent_marimo_source(
            "test_generate_filecontents_toplevel_pytest"
        )
        assert "import marimo" in source

    @staticmethod
    async def test_generate_filecontents_with_annotation_typing() -> None:
        source = await get_idempotent_marimo_source(
            "test_app_with_annotation_typing"
        )
        assert "import marimo" in source

    @staticmethod
    async def test_unparsable_cell_with_triple_quotes_roundtrip() -> None:
        """Test that unparsable cells with triple quotes round-trip correctly.

        This tests the idempotency of the codegen for unparsable cells that
        contain triple quotes, which require escaped strings instead of raw
        strings.
        """
        source = await get_idempotent_marimo_source(
            "test_unparsable_cell_with_triple_quotes"
        )
        assert "import marimo" in source
        # Verify the escaped triple quotes pattern is preserved
        assert '"""' in source or '\\"\\"\\"' in source


@pytest.fixture
def marimo_app() -> App:
    return mod.app


class TestApp:
    @staticmethod
    def test_run(marimo_app: App) -> None:
        outputs, defs = marimo_app.run()
        assert outputs == (None, "z", None)
        assert defs == {"x": 0, "y": 1, "z": 2, "a": 1}

    @staticmethod
    def test_app_with_title(marimo_app: App) -> None:
        """Update title in app config"""
        NEW_TITLE = "test_title"
        marimo_internal_app = InternalApp(marimo_app)
        assert marimo_internal_app.config.app_title is None
        marimo_internal_app.update_config({"app_title": NEW_TITLE})
        assert marimo_internal_app.config.app_title == "test_title"


class TestToFunctionDef:
    def test_tofunctiondef_one_def(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            ["@app.cell", "def foo():", "    x = 0", "    return (x,)"]
        )
        assert fndef == expected

    def test_tofunctiondef_one_ref(self) -> None:
        code = "y + 1"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(["@app.cell", "def foo(y):", "    y + 1"])
        assert fndef == expected

    def test_tofunctiondef_empty_cells(self) -> None:
        code = ""
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(["@app.cell", "def foo():", "    return"])

        code = "\n #\n"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        expected = cleandoc(
            """
            @app.cell
            def foo():

                 #

                return
            """
        )
        assert fndef == expected

    def test_tofunctiondef_builtin_not_a_ref(self) -> None:
        code = "print(y)"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(["@app.cell", "def foo(y):", "    print(y)"])
        assert fndef == expected

    def test_bare_return_stripped_unused_def(self) -> None:
        # cell defines x, but x is not referenced by any other cell
        # (used_refs=set()) -> defs=() -> bare return stripped
        code = "x = 1"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", used_refs=set())
        assert "return" not in fndef
        expected = "\n".join(["@app.cell", "def foo():", "    x = 1"])
        assert fndef == expected

    def test_bare_return_kept_single_trailing_newline(self) -> None:
        # cell.code ends with \n → blank line before return → keep return
        code = "x = 1\n"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", used_refs=set())
        assert fndef.endswith("    return")

    def test_bare_return_kept_multiple_trailing_newlines(self) -> None:
        # cell.code ends with \n\n → multiple blank lines before return → keep return
        code = "x = 1\n\n"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", used_refs=set())
        assert fndef.endswith("    return")

    def test_bare_return_kept_only_comments(self) -> None:
        # only comments, no AST statements → keep return (function must have a body)
        code = "# just a comment"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        assert fndef.endswith("    return")

    def test_bare_return_kept_empty_cell(self) -> None:
        # empty cell → keep return (function must have a body)
        code = ""
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        assert fndef.endswith("    return")

    def test_bare_return_kept_single_funcdef(self) -> None:
        # single function def → keep return to prevent toplevel reclassification
        code = "def helper():\n    pass"
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo", used_refs=set())
        assert "    return" in fndef

    def test_tofunctiondef_refs_and_defs(self) -> None:
        code = "\n".join(["y = x", "z = x", "z = w + y"])
        cell = compile_cell(code)
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            ["@app.cell", "def foo(w, x):"]
            + ["    " + line for line in code.split("\n")]
            + ["    return y, z"]
        )
        assert fndef == expected

    def test_with_empty_config(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        cell = cell.configure(CellConfig())
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            ["@app.cell", "def foo():", "    x = 0", "    return (x,)"]
        )
        assert fndef == expected

    def test_with_some_config(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        cell = cell.configure(CellConfig(disabled=True))
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            [
                "@app.cell(disabled=True)",
                "def foo():",
                "    x = 0",
                "    return (x,)",
            ]
        )
        assert fndef == expected

    def test_with_all_config(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        cell = cell.configure(
            CellConfig(disabled=True, hide_code=True, expand_output=True)
        )
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            [
                "@app.cell(disabled=True, hide_code=True, expand_output=True)",
                "def foo():",
                "    x = 0",
                "    return (x,)",
            ]
        )
        assert fndef == expected

    def test_with_expand_output(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        cell = cell.configure(CellConfig(expand_output=True))
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            [
                "@app.cell(expand_output=True)",
                "def foo():",
                "    x = 0",
                "    return (x,)",
            ]
        )
        assert fndef == expected

    def test_expand_output_omitted_when_false(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        cell = cell.configure(CellConfig(expand_output=False))
        assert codegen.to_functiondef(cell, "foo").startswith("@app.cell\n")

    def test_dotted_names_filtered_from_signature(self) -> None:
        """Test that dotted names (like SQL schema.table references) are filtered out from function signatures."""
        # Create a cell with a dotted reference in refs (simulating SQL schema.table)
        code = "result = some_function()"
        cell = compile_cell(code)

        # Manually add a dotted reference to simulate SQL schema.table reference
        # This would normally happen when SQL references are parsed
        cell.refs.add("my_schema.pokemon_db")

        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            [
                "@app.cell",
                "def foo(some_function):",
                "    result = some_function()",
                "    return (result,)",
            ]
        )
        assert fndef == expected

        # Verify that the dotted name is not in the function signature
        assert "my_schema.pokemon_db" not in fndef
        assert "def foo(my_schema.pokemon_db" not in fndef

    def test_sql_defs_filtered_from_return(self) -> None:
        """Test that SQL definitions are filtered from return but can still be referenced."""

        # Cell 1: defines a SQL variable (cars) - should NOT be in return
        code1 = "empty = mo.sql('CREATE TABLE cars_df ();')"
        # Cell 2: uses the SQL variable (cars) - should appear in signature
        code2 = "result = cars_df.filter(lambda x: x > 0); empty"
        expected = wrap_generate_filecontents(
            [code1, code2], ["cell1", "cell2"]
        )
        assert (
            "\n".join(
                [
                    "@app.cell",
                    "def cell1(mo):",
                    "    empty = mo.sql('CREATE TABLE cars_df ();')",
                    "    return (empty,)",  # Doesn't return cars_df
                    "",
                    "",
                    "@app.cell",
                    "def cell2(cars_df, empty):",
                    "    result = cars_df.filter(lambda x: x > 0); empty",
                ]
            )
            in expected
        )

    def test_should_remove_defaults(self) -> None:
        code = "x = 0"
        cell = compile_cell(code)
        cell = cell.configure(CellConfig(disabled=False, hide_code=False))
        fndef = codegen.to_functiondef(cell, "foo")
        expected = "\n".join(
            [
                "@app.cell",
                "def foo():",
                "    x = 0",
                "    return (x,)",
            ]
        )
        assert fndef == expected

    def test_fn_with_empty_config(self) -> None:
        code = "\n".join(["def foo():", "    x = 0", "    return (x,)"])
        cell = compile_cell(code)
        cell = cell.configure(CellConfig())
        fndef = codegen.to_top_functiondef(cell)
        expected = "@app.function\n" + code
        assert fndef == expected

    def test_fn_with_all_config(self) -> None:
        code = "\n".join(["def foo():", "    x = 0", "    return (x,)"])
        cell = compile_cell(code)
        cell = cell.configure(CellConfig(disabled=True, hide_code=True))
        fndef = codegen.to_top_functiondef(cell)
        expected = "@app.function(disabled=True, hide_code=True)\n" + code
        assert fndef == expected


def test_markdown_invalid() -> None:
    expected = wrap_generate_filecontents(
        ['mo.md("Unclosed string)', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise
    expected = wrap_generate_filecontents(
        ['mo.md("Unclosed call"', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: triple quotes close prematurely leaving invalid syntax
    expected = wrap_generate_filecontents(
        ['mo.md("""some text """ and more)', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: triple quotes in middle breaking the call
    expected = wrap_generate_filecontents(
        ['mo.md("""content """ extra stuff""")', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Unparsable: f-string with triple quotes breaking syntax
    expected = wrap_generate_filecontents(
        ['mo.md(f"""value {x} """ broken)', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: nested quotes causing premature closure
    expected = wrap_generate_filecontents(
        ['mo.md("""text with """ in middle""")', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Unparsable: double-quoted string with triple quotes breaking it
    expected = wrap_generate_filecontents(
        ['mo.md("some """ text")', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: f-string with triple quotes inside interpolation
    expected = wrap_generate_filecontents(
        ['mo.md(f"value {"""test"""} more")', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Unparsable: f-string with triple quotes breaking the f-string itself
    expected = wrap_generate_filecontents(
        ['mo.md(f"text """ {x}")', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: triple-quoted f-string with triple quotes in content
    expected = wrap_generate_filecontents(
        ['mo.md(f"""start """ middle {y}""")', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Unparsable: f-string with triple quotes AND invalid syntax in interpolation
    expected = wrap_generate_filecontents(
        ['mo.md(f"text {$$$}")', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: unclosed triple-quote docstring with content
    expected = wrap_generate_filecontents(
        ['"""unclosed docstring\nwith """ content', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Unparsable: broken f-string with triple quotes
    expected = wrap_generate_filecontents(
        ['f"value {x} with """', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Unparsable: string with triple quotes not closed properly
    expected = wrap_generate_filecontents(
        ['"string content """', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # 0.17.3 parse variation
    expected = wrap_generate_filecontents(
        [
            '''mo.md("
            r"""some text"""
        )''',
            "import marimo as mo",
        ],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise


def test_markdown_with_alt_strings() -> None:
    # Basic triple quotes in middle
    expected = wrap_generate_filecontents(
        ['mo.md(\'has """\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    expected = wrap_generate_filecontents(
        ['mo.md(\'has """\\"\\\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Triple quotes at start
    expected = wrap_generate_filecontents(
        ['mo.md(\'"""followed by text\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Triple quotes at end
    expected = wrap_generate_filecontents(
        ['mo.md(\'text followed by"""\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Only triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'"""\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Multiple triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'first""" middle """end\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Four consecutive quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'Text with """"more\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Five consecutive quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'Text with """""more\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Six consecutive quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'Text with """"""more\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Escaped quote before triple
    expected = wrap_generate_filecontents(
        ['mo.md(\'Text with \\\\"""""more\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Triple quotes with whitespace
    expected = wrap_generate_filecontents(
        ['mo.md(\' """ \')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Inline code with triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'Use `"""` for docstrings\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # HTML/markdown with triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'<div>"""</div>\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # JSON with many quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'{"key": """value"""}\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # With headers
    expected = wrap_generate_filecontents(
        ['mo.md(\'# Header with """\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # With links
    expected = wrap_generate_filecontents(
        ['mo.md(\'[link](""") more\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # With bold/italic
    expected = wrap_generate_filecontents(
        ['mo.md(\'**bold """ text**\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Simplest case - space-separated triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\' """ \')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # With one char separator
    expected = wrap_generate_filecontents(
        ['mo.md(\'a"""b\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Alternating quote patterns
    expected = wrap_generate_filecontents(
        ['mo.md(\'Text " "" """ """\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Two quotes (not triple)
    expected = wrap_generate_filecontents(
        ["mo.md('Text with \"\" quotes')", "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Seven quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'Text with """"""" quotes\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # No space around triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'a"""b\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Space before only
    expected = wrap_generate_filecontents(
        ['mo.md(\'a """b\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Space after only
    expected = wrap_generate_filecontents(
        ['mo.md(\'a""" b\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Space both sides
    expected = wrap_generate_filecontents(
        ['mo.md(\'a """ b\')', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Using f-string single quotes with triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md(f\'value {x} with """\')', "import marimo as mo", "x = 1"],
        ["a", "b", "c"],
    )
    ast.parse(expected)  # should not raise

    # Using f-string double quotes with escaped triple quotes
    expected = wrap_generate_filecontents(
        [
            'mo.md(f"value {y} with \\"\\"\\" here")',
            "import marimo as mo",
            "y = 2",
        ],
        ["a", "b", "c"],
    )
    ast.parse(expected)  # should not raise

    # Using f-string triple quotes with escaped triple quotes
    expected = wrap_generate_filecontents(
        [
            'mo.md(f"""value {z} with \\"\\"\\" content""")',
            "import marimo as mo",
            "z = 3",
        ],
        ["a", "b", "c"],
    )
    ast.parse(expected)  # should not raise

    # f-string with multiple interpolations and triple quotes
    expected = wrap_generate_filecontents(
        [
            'mo.md(f"first {a} then \\"\\"\\" then {b}")',
            "import marimo as mo",
            "a = 1; b = 2",
        ],
        ["a", "b", "c"],
    )
    ast.parse(expected)  # should not raise

    # Raw f-string triple quotes with content
    expected = wrap_generate_filecontents(
        [
            'mo.md(fr"""raw {c} with \\"\\"\\" text""")',
            "import marimo as mo",
            "c = 4",
        ],
        ["a", "b", "c"],
    )
    ast.parse(expected)  # should not raise


def test_previous_problematic_cases() -> None:
    # All of these cases fail under 0.17.3 but should parse correctly now.
    # Bug resulting from mixed quote types.

    # Using double quotes with escaped triple quotes
    expected = wrap_generate_filecontents(
        ['mo.md("text with \\"\\"\\" here")', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Using triple quotes with escaped triple quotes inside
    expected = wrap_generate_filecontents(
        ['mo.md("""content with \\"\\"\\" inside""")', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # With lists
    expected = wrap_generate_filecontents(
        ['mo.md(\'- item with """\\n- another item\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Shell commands with quotes
    expected = wrap_generate_filecontents(
        ['mo.md(\'Run: echo """hello"""\\\'\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Quote blocks with triple quotes
    expected = wrap_generate_filecontents(
        [
            'mo.md(\'> Quote with """\\n> More content\')',
            "import marimo as mo",
        ],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise
    # Docstring examples in markdown
    expected = wrap_generate_filecontents(
        [
            'mo.md(\'Python docstrings use triple quotes:\\n"""\\nThis is a docstring\\n"""\')',
            "import marimo as mo",
        ],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Markdown with code blocks containing quotes
    expected = wrap_generate_filecontents(
        [
            'mo.md(\'```python\\nprint(""" hello """)\\n```\')',
            "import marimo as mo",
        ],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Triple quotes with newlines
    expected = wrap_generate_filecontents(
        ['mo.md(\'\\nline1 with """\\nline2\\n\')', "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Triple quotes with single quotes
    expected = wrap_generate_filecontents(
        ["mo.md('Text with \"\"\" and \\'single\\'')", "import marimo as mo"],
        ["a", "b"],
    )
    ast.parse(expected)  # should not raise

    # Double quotes with triple quotes at start
    expected = wrap_generate_filecontents(
        ['mo.md("\\"\\"\\" at start")', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise

    # Triple quotes with triple quotes at end
    expected = wrap_generate_filecontents(
        ['mo.md("""at end \\"\\"\\"""")', "import marimo as mo"], ["a", "b"]
    )
    ast.parse(expected)  # should not raise


def test_recover(tmp_path: Path) -> None:
    cells: NotebookV1 = {
        "version": "1",
        "metadata": {"marimo_version": __version__},
        "cells": [
            {"name": "a", "code": '"santa"\n\n"clause"\n\n\n'},
            {"name": "b", "code": ""},
            {"name": "c", "code": "\n123"},
        ],
    }
    filecontents = json.dumps(cells)
    # keep open for windows compat
    tempfile_name = tmp_path / "test.py"
    tempfile_name.write_text(filecontents)
    recovered = codegen.recover(tempfile_name)

    codes = [
        '"santa"\n\n"clause"\n\n\n',
        "",
        "\n123",
    ]
    names = ["a", "b", "c"]

    expected = wrap_generate_filecontents(codes, names)
    assert recovered == expected


# TODO(akshayka): more tests for attributes, classdefs, and closures
# TODO(akshayka): test builtin functions
# TODO(akshayka): test delete cell


def test_get_header_comments() -> None:
    filepath = get_filepath("test_get_header_comments")
    comments = codegen.get_header_comments(filepath)

    assert comments, "No comments found"
    assert '"""Docstring"""' in comments, "Docstring not found"
    assert '"""multi\n    line\n"""' in comments, "Multiline string not found"
    assert "# A copyright" in comments, "Comment not found"
    assert "# A linter" in comments, "Comment not found"


def test_get_header_comments_invalid() -> None:
    filepath = get_filepath("test_get_header_comments_invalid")
    comments = codegen.get_header_comments(filepath)

    assert comments is None, "Comments found when there should be none"


@pytest.mark.parametrize("method", ["sql", "execute"])
def test_sqls(method: str) -> None:
    cell = compile_cell(
        f'_db.{method}("SELECT * FROM foo")\n'
        f'_db.{method}(f"SELECT * FROM bar WHERE id = {{_value}}")'
    )
    with patch("ast.parse", side_effect=AssertionError("Unexpected parse")):
        assert cell.sqls == [
            "SELECT * FROM foo",
            "SELECT * FROM bar WHERE id = 1",
        ]
        assert cell.raw_sqls == [
            "SELECT * FROM foo",
            "SELECT * FROM bar WHERE id = {_value}",
        ]


def test_no_sql_skips_visitor() -> None:
    cell = compile_cell("x = 1")
    with patch("marimo._ast.cell.SQLVisitor") as visitor:
        assert cell.sqls == []
        assert cell.raw_sqls == []
        visitor.assert_not_called()


def test_is_internal_cell_name() -> None:
    assert is_internal_cell_name("__")
    assert is_internal_cell_name("_")
    assert not is_internal_cell_name("___")
    assert not is_internal_cell_name("__1213123123")
    assert not is_internal_cell_name("foo")


def test_format_tuple_elements() -> None:
    kv_case = codegen.format_tuple_elements(
        "@app.fn(...)",
        ("a", "b", "c"),
    )
    assert kv_case == "@app.fn(a, b, c)"

    indent_case = codegen.format_tuple_elements(
        "def fn(...):", ("a", "b", "c"), indent=True
    )
    assert indent_case == "    def fn(a, b, c):"

    multiline_case = codegen.format_tuple_elements(
        "return (...)",
        (
            "very",
            "long",
            "arglist",
            "that",
            "exceeds",
            "maximum",
            "characters",
            "for",
            "some",
            "reason",
            "or",
            "the",
            "other",
            "wowza",
        ),
        allowed_naked=True,
    )
    assert multiline_case == (
        "return (\n    "
        "very,\n    long,\n    arglist,\n    that,\n    exceeds,\n    maximum,\n"
        "    characters,\n    for,\n    some,\n    reason,\n"
        "    or,\n    the,\n    other,\n    wowza,\n)"
    )

    long_case = codegen.format_tuple_elements(
        "return (...)",
        (
            "very_long_name_that_exceeds_76_characters_for_some_reason_or_the_other_woowee",
        ),
        allowed_naked=True,
    )
    assert long_case == (
        "return (\n    "
        "very_long_name_that_exceeds_76_characters_for_some_reason_or_the_other_woowee,"
        "\n)"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # Imports - need blank line
        ("import os", True),
        ("from os import path", True),
        ("x = 1\rimport os\r", True),
        ("from module import (\n    a,\n    b,\n)", True),
        ("from module import (\n    a,\n    b,\n)  # inline comment", True),
        # Multiline import with trailing comment on new line - NO blank line
        ("from module import (\n    a,\n    b,\n)\n# trailing comment", False),
        # Function/class defs - need blank line
        ("def foo():\n    pass", True),
        ('def foo():\n    return "a\u2028b"', True),
        ("async def foo():\n    pass", True),
        ("class Foo:\n    pass", True),
        # Trailing whitespace still needs blank line
        ("import os\n  ", True),
        # Trailing comment on next line - NO blank line
        ("def foo():\n    pass\n# comment", False),
        ("import os\n# comment", False),
        # Regular statements - NO blank line
        ("x = 1", False),
        ("if True:\n    pass", False),
        # Import followed by other statement - NO blank line
        ("import os\nx = 1", False),
        # Empty code - NO blank line
        ("", False),
    ],
    ids=[
        "import",
        "from_import",
        "import_after_cr",
        "multiline_import",
        "multiline_import_inline_comment",
        "multiline_import_trailing_comment",
        "function_def",
        "function_with_line_separator",
        "async_function_def",
        "class_def",
        "trailing_whitespace",
        "function_trailing_comment",
        "import_trailing_comment",
        "assignment",
        "if_statement",
        "import_then_assignment",
        "empty",
    ],
)
def test_needs_trailing_blank_line(code: str, expected: bool) -> None:
    """Test _needs_trailing_blank_line for ruff compatibility.

    Ruff adds a blank line after imports, function defs, and class defs,
    but NOT when there's trailing content like comments on a new line.
    Inline comments (same line) are ignored by ruff.
    """
    from marimo._ast.parse import ast_parse
    from marimo._ast.serialization import _needs_trailing_blank_line

    assert _needs_trailing_blank_line(ast_parse(code), code) is expected


@pytest.mark.parametrize(
    ("code", "expected_pattern", "unexpected_pattern"),
    [
        # Import only - return stripped (no blank line added)
        (
            "import datetime",
            "    import datetime",
            "    import datetime\n\n    return",
        ),
        # Import then assignment - return stripped (last stmt is assignment)
        (
            "import datetime\nx = 1",
            "    import datetime\n    x = 1",
            "    import datetime\n    x = 1\n    return",
        ),
        # Function def - blank line before return
        (
            "def foo():\n    return x",
            "        return x\n\n    return",
            None,
        ),
        # Function def with trailing comment - no extra blank line
        (
            "def foo():\n    pass\n# comment",
            "    # comment\n    return",
            "    # comment\n\n    return",
        ),
        # Multiline import - return stripped (no blank line added)
        (
            "from module import (\n    a,\n    b,\n)",
            "    from module import (\n        a,\n        b,\n    )",
            "    )\n\n    return",
        ),
    ],
    ids=[
        "import_only",
        "import_then_assignment",
        "function_def",
        "function_trailing_comment",
        "multiline_import",
    ],
)
def test_ruff_blank_line_in_generated_code(
    code: str, expected_pattern: str, unexpected_pattern: str | None
) -> None:
    """Test that generated code has blank lines where ruff expects them."""
    result = codegen.generate_filecontents(
        codes=[code],
        names=["_"],
        cell_configs=[CellConfig()],
    )
    assert expected_pattern in result
    if unexpected_pattern:
        assert unexpected_pattern not in result


CODE_CLASS = """
class MyClass:
    def method_one(self):
        pass
"""

CODE_FACTORY = """
class MyFactory:
    def apply(self):
        return None

    def create(self):
        return MyClass()
""".strip()

CODE_FUNCTION = """
def my_function():
    return 42
""".strip()

CODE_DECORATOR = """
def some_decorator(param):
    def decorator(func):
        def wrapper(*args, **kwargs):
            return func(*args, **kwargs)
        return wrapper
    return decorator
""".strip()

CODE_DECORATED_FUNCTION = """
@some_decorator(param=True)
def my_decorated_function():
    return "decorated"
""".strip()

CODE_CLASS_WITH_CLASS_VAR = """
class Config:
    setting = Dependency()
""".strip()

CODE_DEPENDENCY = """
class Dependency:
    pass
""".strip()

CODE_CLASS_WITH_TYPE_HINTS = """
class Processor:
    def process(self, data: Data) -> Result:
        return Result()
""".strip()

CODE_DATA = """
class Data:
    pass
""".strip()

CODE_RESULT = """
class Result:
    pass
""".strip()

CODE_PARENT_CLASS = """
class Parent:
    def parent_method(self):
        pass
""".strip()

CODE_CHILD_CLASS = """
class Child(Parent):
    def child_method(self):
        pass
""".strip()

CODE_CLASS_WITH_INIT = """
class Container:
    def __init__(self):
        self.item = Item()
""".strip()

CODE_ITEM = """
class Item:
    pass
""".strip()

CODE_CLASS_WITH_PROPERTY = """
class PropertyClass:
    @property
    def value(self) -> int:
        return 42

    @value.setter
    def value(self, val: int):
        pass
""".strip()

CODE_ASYNC_FUNCTION = """
async def async_fetch():
    return "data"
""".strip()

CODE_FUNCTION_WITH_DEFAULT = """
def process(formatter=default_formatter()):
    return formatter
""".strip()

CODE_DEFAULT_FORMATTER = """
def default_formatter():
    return "default"
""".strip()


class TestTopLevelSerialization:
    """Test top-level (reusable) function/class serialization."""

    @staticmethod
    def test_class_with_method_order_independence() -> None:
        """Test that class method order doesn't affect serialization."""

        result1 = _strip_header_footer(
            wrap_generate_filecontents([CODE_FACTORY, CODE_CLASS])
        )

        # Verify the first ordering output
        assert result1 == snapshot(
            """\
@app.class_definition
class MyFactory:
    def apply(self):
        return None

    def create(self):
        return MyClass()


@app.class_definition
class MyClass:
    def method_one(self):
        pass\
"""
        )

        result2 = _strip_header_footer(
            wrap_generate_filecontents([CODE_CLASS, CODE_FACTORY])
        )

        # Verify the second ordering output (method order is different but still @app.class_definition)
        assert result2 == snapshot(
            """\
@app.class_definition
class MyClass:
    def method_one(self):
        pass


@app.class_definition
class MyFactory:
    def apply(self):
        return None

    def create(self):
        return MyClass()\
"""
        )

    @staticmethod
    def test_function_serialization() -> None:
        """Test function serialization."""
        result = _strip_header_footer(
            wrap_generate_filecontents([CODE_FUNCTION])
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.function
def my_function():
    return 42\
"""
        )

    @staticmethod
    def test_decorated_function_serialization() -> None:
        """Test decorated function serialization."""
        result = _strip_header_footer(
            wrap_generate_filecontents(
                [CODE_DECORATOR, CODE_DECORATED_FUNCTION]
            )
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.function
def some_decorator(param):
    def decorator(func):
        def wrapper(*args, **kwargs):
            return func(*args, **kwargs)
        return wrapper
    return decorator


@app.function
@some_decorator(param=True)
def my_decorated_function():
    return "decorated"\
"""
        )

    @staticmethod
    def test_decorated_function_out_of_order() -> None:
        """Test decorated function serialization."""
        result = _strip_header_footer(
            wrap_generate_filecontents(
                [CODE_DECORATED_FUNCTION, CODE_DECORATOR]
            )
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.cell
def _():
    @some_decorator(param=True)
    def my_decorated_function():
        return "decorated"

    return


@app.function
def some_decorator(param):
    def decorator(func):
        def wrapper(*args, **kwargs):
            return func(*args, **kwargs)
        return wrapper
    return decorator\
"""
        )

    @staticmethod
    def test_class_with_class_variable() -> None:
        """Test class with class variable referencing another class."""
        result = _strip_header_footer(
            wrap_generate_filecontents(
                [CODE_CLASS_WITH_CLASS_VAR, CODE_DEPENDENCY]
            )
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.cell
def _():
    class Config:
        setting = Dependency()

    return


@app.class_definition
class Dependency:
    pass\
"""
        )

    @staticmethod
    def test_class_with_type_hints() -> None:
        """Test class with type hints referencing other classes."""
        result = _strip_header_footer(
            wrap_generate_filecontents(
                [CODE_CLASS_WITH_TYPE_HINTS, CODE_DATA, CODE_RESULT]
            )
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.cell
def _():
    class Processor:
        def process(self, data: Data) -> Result:
            return Result()

    return


@app.class_definition
class Data:
    pass


@app.class_definition
class Result:
    pass\
"""
        )

    @staticmethod
    def test_class_inheritance() -> None:
        """Test class inheritance."""
        result = _strip_header_footer(
            wrap_generate_filecontents([CODE_PARENT_CLASS, CODE_CHILD_CLASS])
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.class_definition
class Parent:
    def parent_method(self):
        pass


@app.class_definition
class Child(Parent):
    def child_method(self):
        pass\
"""
        )

    @staticmethod
    def test_class_inheritance_out_of_order() -> None:
        """Test class inheritance with out-of-order definitions."""
        result = _strip_header_footer(
            wrap_generate_filecontents([CODE_CHILD_CLASS, CODE_PARENT_CLASS])
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.cell
def _():
    class Child(Parent):
        def child_method(self):
            pass

    return


@app.class_definition
class Parent:
    def parent_method(self):
        pass\
"""
        )

    @staticmethod
    def test_class_with_init_referencing_other_class() -> None:
        """Test class with __init__ that references another class."""
        result = _strip_header_footer(
            wrap_generate_filecontents([CODE_CLASS_WITH_INIT, CODE_ITEM])
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.class_definition
class Container:
    def __init__(self):
        self.item = Item()


@app.class_definition
class Item:
    pass\
"""
        )

    @staticmethod
    def test_class_with_property_decorator() -> None:
        """Test class with @property decorator."""
        result = _strip_header_footer(
            wrap_generate_filecontents([CODE_CLASS_WITH_PROPERTY])
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.class_definition
class PropertyClass:
    @property
    def value(self) -> int:
        return 42

    @value.setter
    def value(self, val: int):
        pass\
"""
        )

    @staticmethod
    def test_async_function() -> None:
        """Test async function serialization."""
        result = _strip_header_footer(
            wrap_generate_filecontents([CODE_ASYNC_FUNCTION])
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.function
async def async_fetch():
    return "data"\
"""
        )

    @staticmethod
    def test_function_with_default_arg_calling_function() -> None:
        """Test function with default argument that calls another function."""
        result = _strip_header_footer(
            wrap_generate_filecontents(
                [CODE_DEFAULT_FORMATTER, CODE_FUNCTION_WITH_DEFAULT]
            )
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.function
def default_formatter():
    return "default"


@app.function
def process(formatter=default_formatter()):
    return formatter\
"""
        )

    @staticmethod
    def test_function_with_default_arg_calling_function_out_of_order() -> None:
        """Test function with default argument that calls another function (out of order)."""
        result = _strip_header_footer(
            wrap_generate_filecontents(
                [CODE_FUNCTION_WITH_DEFAULT, CODE_DEFAULT_FORMATTER]
            )
        )
        ast.parse(result)  # Make sure doesn't raise
        assert result == snapshot(
            """\
@app.cell
def _():
    def process(formatter=default_formatter()):
        return formatter

    return


@app.function
def default_formatter():
    return "default"\
"""
        )

    @staticmethod
    def test_demoted_function_cell_name_anonymized() -> None:
        """A `@app.function` cell that gets demoted to a regular cell should
        serialize with the canonical `_` name, not the original function
        name. Regression test for `marimo check --fix` keeping the function
        name in the cell signature.
        """
        from marimo._convert.converters import MarimoConvert

        source = """\
import marimo

__generated_with = "0.0.0"
app = marimo.App()


@app.function
def deco(func):
    return func


@app.cell
def _():
    x = 2
    return (x,)


@app.function
@deco
def foo():
    return "Hello" * x


@app.cell
def _(foo):
    foo()
    return


if __name__ == "__main__":
    app.run()
"""
        result = _strip_header_footer(MarimoConvert.from_py(source).to_py())
        ast.parse(result)
        # The demoted cell signature must be `def _(...)`, not `def foo(...)`.
        assert "@app.cell\ndef foo(" not in result
        assert result == snapshot(
            """\
@app.function
def deco(func):
    return func


@app.cell
def _():
    x = 2
    return (x,)


@app.cell
def _(x):
    @deco
    def foo():
        return "Hello" * x

    return (foo,)


@app.cell
def _(foo):
    foo()\
"""
        )

    @staticmethod
    def test_demoted_class_cell_name_anonymized() -> None:
        """A `@app.class_definition` cell demoted because of cell-defined refs
        should also serialize with `_`, not the original class name."""
        from marimo._convert.converters import MarimoConvert

        source = """\
import marimo

__generated_with = "0.0.0"
app = marimo.App()


@app.cell
def _():
    base_value = 10
    return (base_value,)


@app.class_definition
class MyClass:
    value = base_value


if __name__ == "__main__":
    app.run()
"""
        result = _strip_header_footer(MarimoConvert.from_py(source).to_py())
        ast.parse(result)
        # The demoted cell signature must be `def _(...)`, not `def MyClass(...)`.
        assert "@app.cell\ndef MyClass(" not in result
        assert "@app.cell\ndef _(" in result


def _strip_header_footer(source: str) -> str:
    """Strip up to app = marimo.App() and after if __name__ == "__main__":"""
    header = "app = marimo.App()\n\n"
    code_start = source.index(header)
    code_end = source.index('if __name__ == "__main__":')
    return source[code_start + len(header) : code_end].strip()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # Already formatted: identity
        ('mo.md(r"""\nA\n""")', 'mo.md(r"""\nA\n""")'),
        # Inline comment after the call keeps its leading whitespace (#10976)
        (
            'mo.md(r"""\nA\n""")  # noqa: E501',
            'mo.md(r"""\nA\n""")  # noqa: E501',
        ),
        # Comments on their own lines, before and after
        (
            '# lead\n\nmo.md(r"""\nA\n""")\n# trail',
            '# lead\n\nmo.md(r"""\nA\n""")\n# trail',
        ),
        # Reformatting the call preserves the inline comment
        (
            'mo.md(\n    r"""\n    A\n    """\n)  # noqa: E501',
            'mo.md(r"""\nA\n""")  # noqa: E501',
        ),
        # Non-ASCII content does not shift the comment position
        (
            'mo.md(r"""\nÄé\n""")  # noqa: É',
            'mo.md(r"""\nÄé\n""")  # noqa: É',
        ),
        # Parentheses around the call are kept
        ('(mo.md("x"))', '(mo.md("""\nx\n"""))'),
        ('mo.md(("x"))', 'mo.md("""\nx\n""")'),
    ],
)
def test_format_markdown_preserves_surrounding_source(
    code: str, expected: str
) -> None:
    assert codegen.format_markdown(compile_cell(code)) == expected


@pytest.mark.skipif(
    sys.version_info < (3, 15), reason="`lazy import` requires Python 3.15"
)
class TestLazyImports:
    @staticmethod
    def test_lazy_import_in_regular_cell_saves_as_unparsable_cell(
        tmp_path: Path,
    ) -> None:
        contents = wrap_generate_filecontents(
            ["lazy import json", "x = 1"], ["one", "two"]
        )
        assert "app._unparsable_cell" in contents
        assert "lazy import json" in contents
        compile(contents, "<notebook>", "exec")
        path = tmp_path / "notebook.py"
        path.write_text(contents)
        app = load.load_app(path)
        assert app is not None
        assert list(app._cell_manager.codes()) == ["lazy import json", "x = 1"]

    @staticmethod
    def test_lazy_import_in_setup_cell_serializes(tmp_path: Path) -> None:
        contents = wrap_generate_filecontents(
            ["lazy import json\nX = 1", "y = json.dumps(X)"],
            [SETUP_CELL_NAME, "two"],
        )
        assert "with app.setup:" in contents
        assert "    lazy import json" in contents
        assert "app._unparsable_cell" not in contents
        compile(contents, "<notebook>", "exec")
        path = tmp_path / "notebook.py"
        path.write_text(contents)
        app = load.load_app(path)
        assert app is not None
        assert list(app._cell_manager.codes()) == [
            "lazy import json\nX = 1",
            "y = json.dumps(X)",
        ]
        _, defs = run_path(str(path))["app"].run()
        assert defs["y"] == "1"


def _markdown_value(code: str) -> str:
    (stmt,) = ast.parse(code).body
    (arg,) = stmt.value.args  # type: ignore[attr-defined]
    if isinstance(arg, ast.JoinedStr):
        (arg,) = arg.values
    assert isinstance(arg, ast.Constant)
    assert isinstance(arg.value, str)
    return arg.value


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # Raw string: a doubled quote is content, not an escape
        (
            'mo.md(\n    r"""\n    !!! tip ""\n    """\n)',
            'mo.md(r"""\n!!! tip ""\n""")',
        ),
        # Raw string: a code sample with an empty JS string stays terminated
        (
            'mo.md(\n    r"""\n    const myVar = "";\n    """\n)',
            'mo.md(r"""\nconst myVar = "";\n""")',
        ),
        # Non-raw string: an escaped backslash stays escaped
        (
            'mo.md(\n    """\n    `field=\'value\\\\.data\'`\n    """\n)',
            'mo.md("""\n`field=\'value\\\\.data\'`\n""")',
        ),
        # Non-raw string: escape sequences are kept as written
        ('mo.md("tab\\there")', 'mo.md("""\ntab\\there\n""")'),
        # f-string: doubled braces stay doubled
        ('mo.md(f"{{x}}")', 'mo.md(f"""\n{{x}}\n""")'),
        # A bare triple quote in the body cannot move into """ quotes
        ('mo.md(r\'has """\')', "mo.md(r'''\nhas \"\"\"\n''')"),
        ('mo.md(\'has """\')', "mo.md('''\nhas \"\"\"\n''')"),
    ],
)
def test_format_markdown_preserves_string_value(
    code: str, expected: str
) -> None:
    formatted = codegen.format_markdown(compile_cell(code))
    assert formatted == expected
    with warnings.catch_warnings():
        # An invalid escape sequence is only a SyntaxWarning
        warnings.simplefilter("error")
        compile(formatted, "<cell>", "exec")
    assert (
        _markdown_value(formatted)
        == "\n" + dedent(_markdown_value(code)).strip() + "\n"
    )


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # Two or more trailing spaces are a Markdown hard line break
        ('mo.md("""\n    a  \n    b\n""")', 'mo.md("""\na  \nb\n""")'),
        ('mo.md("""\n    a   \n    b\n""")', 'mo.md("""\na   \nb\n""")'),
        # A hard break at the end of the cell renders nothing, so it is dropped
        ('mo.md("""\n    a  \n    b  \n""")', 'mo.md("""\na  \nb\n""")'),
        # A single trailing space, a tab and whitespace-only lines are noise
        ('mo.md("""\n    a \n    b\n""")', 'mo.md("""\na\nb\n""")'),
        ('mo.md("""\n    a\t\n    b\n""")', 'mo.md("""\na\nb\n""")'),
        ('mo.md("""\n    a\n      \n    b\n""")', 'mo.md("""\na\n\nb\n""")'),
    ],
)
def test_format_markdown_trailing_whitespace(code: str, expected: str) -> None:
    assert codegen.format_markdown(compile_cell(code)) == expected


def test_markdown_hard_line_break_survives_save(tmp_path: Path) -> None:
    import marimo as mo

    path = tmp_path / "notebook.py"
    path.write_text(
        wrap_generate_filecontents(
            [
                "import marimo as mo",
                'mo.md(r"""\nfirst line  \nsecond line\n""")',
            ]
        )
    )
    app = load.load_app(path)
    assert app is not None
    saved = codegen.generate_filecontents(
        codes=list(app._cell_manager.codes()),
        names=list(app._cell_manager.names()),
        cell_configs=list(app._cell_manager.configs()),
    )
    assert "    first line  \n    second line\n" in saved

    path.write_text(saved)
    reloaded = load.load_app(path)
    assert reloaded is not None
    markdown = compiler.extract_markdown(
        list(reloaded._cell_manager.codes())[1]
    )
    assert markdown == "first line  \nsecond line"
    assert "<br" in mo.md(markdown).text


def test_format_markdown_keeps_cell_with_escaped_newline() -> None:
    # Dedenting the physical lines would leave `bar` indented but not `baz`.
    code = 'mo.md("""foo\\n    bar\n    baz""")'
    assert codegen.format_markdown(compile_cell(code)) == code


def test_trailing_comment_on_final_expression_round_trips() -> None:
    from marimo._convert.converters import MarimoConvert

    source = wrap_generate_filecontents(
        ["x = 1", "x  # Uses the default renderer"], ["a", "b"]
    )
    assert "    x  # Uses the default renderer\n" in source
    assert MarimoConvert.from_py(source).to_py() == source


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("def f():\n    return 1  # c", "f"),
        ("def f(): return 1  # c", "f"),
        ('def f():\n    return "🔥"  # fire', "f"),
        ("class A:\n    x = 1  # c", "A"),
        ("import os  # c", SETUP_CELL_NAME),
        ("  # comment\nx = 1", "_"),
        ("# if ready:\n    submit()", "_"),
        ("  # first\n# second", "_"),
    ],
)
def test_comments_survive_save_and_reload(
    tmp_path: Path, code: str, name: str
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        wrap_generate_filecontents([code], [name]), encoding="utf-8"
    )
    app = load.load_app(path)
    assert app is not None
    assert list(app._cell_manager.codes()) == [code]


@pytest.mark.parametrize(
    ("cell", "code"),
    [
        ("with app.setup:\n    import os \\\n\n", "import os"),
        (
            "@app.cell\ndef _():\n# note\n    x = 1\n    return (x,)\n",
            "# note\nx = 1",
        ),
        ("@app.cell\ndef _():\n# note\n    x = 1\n", "# note\nx = 1"),
        (
            (
                "@app.cell\ndef _():\n# if ready:\n  # submit()\n    x = 1\n"
                "    return (x,)\n"
            ),
            "# if ready:\n  # submit()\nx = 1",
        ),
        (
            (
                '@app.cell\ndef _(deco):\n    @deco("""\nline\n      six\n""")\n'
                "    def g():\n        pass\n    return\n"
            ),
            '@deco("""\nline\n      six\n""")\ndef g():\n    pass',
        ),
    ],
)
def test_hand_edited_cell_reloads_as_code(
    tmp_path: Path, cell: str, code: str
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        f"import marimo\n\napp = marimo.App()\n\n{cell}\n\n"
        'if __name__ == "__main__":\n    app.run()\n'
    )
    app = load.load_app(path)
    assert app is not None
    assert list(app._cell_manager.codes()) == [code]


@pytest.mark.parametrize(
    "separator",
    ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
)
def test_save_preserves_separators_in_cell_source(separator: str) -> None:
    from marimo._ast.parse import parse_notebook

    code = f'if True:\n    s = "a{separator}b"  # before{separator}after'
    notebook = parse_notebook(wrap_generate_filecontents([code]))
    assert notebook is not None
    assert notebook.cells[0].code == code


def test_comment_only_setup_with_line_separator() -> None:
    comment = "# before\u2028after"
    source = wrap_generate_filecontents([comment], [SETUP_CELL_NAME])
    assert f"with app.setup:\n    {comment}\n    pass\n" in source
