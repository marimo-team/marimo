from __future__ import annotations

import json
from textwrap import dedent
from typing import TYPE_CHECKING, get_type_hints

import pytest
import yaml

from marimo import __version__
from marimo._ast.app_config import _AppConfig
from marimo._convert.markdown.to_ir import convert_from_md_to_marimo_ir
from marimo._environments import script_metadata
from marimo._islands._island_generator import MarimoIslandGenerator
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.errors import MarimoExceptionRaisedError
from marimo._schemas.islands import ISLANDS_JSON_SCRIPT_TYPE
from marimo._schemas.serialization import (
    AppInstantiation,
    CellDef,
    Header,
    NotebookSerialization,
)
from tests.mocks import snapshotter

if TYPE_CHECKING:
    from pathlib import Path

snapshot = snapshotter(__file__)


def _notebook(
    cells: list[CellDef],
    *,
    options: dict[str, object] | None = None,
    filename: str | None = None,
) -> NotebookSerialization:
    return NotebookSerialization(
        app=AppInstantiation(options=options or {}),
        cells=cells,
        filename=filename,
    )


def _parse_payload_script(script: str) -> dict[str, object]:
    prefix = f'<script type="{ISLANDS_JSON_SCRIPT_TYPE}">'
    suffix = "</script>"
    assert script.startswith(prefix)
    assert script.endswith(suffix)
    return json.loads(script[len(prefix) : -len(suffix)])


def _parse_payload_from_body(body: str) -> dict[str, object]:
    prefix = f'<script type="{ISLANDS_JSON_SCRIPT_TYPE}">'
    suffix = "</script>"
    start = body.index(prefix)
    end = body.index(suffix, start) + len(suffix)
    return _parse_payload_script(body[start:end])


def test_add_code():
    generator = MarimoIslandGenerator()
    generator.add_code("print('Hello, World!')")

    # Check if the cell was added
    assert len(list(generator._app.cell_manager.cells())) == 1


async def test_build():
    generator = MarimoIslandGenerator()
    generator.add_code("print('Hello, World!')")

    # Check if the app is built successfully
    app = await generator.build()
    assert app is not None
    assert generator.has_run is True

    # Check if build() raises an error when called more than once
    with pytest.raises(ValueError):
        await generator.build()


async def test_render():
    generator = MarimoIslandGenerator()
    block1 = generator.add_code("import marimo as mo")
    block2 = generator.add_code("mo.md('Hello, islands!')")
    imageBlock = generator.add_code(
        "mo.image('https://example.com/image.png')"
    )
    jsonBlock = generator.add_code("{'key': 'value'}")
    arrayBlock = generator.add_code("[1, mo.md('Hello')]")

    await generator.build()

    with pytest.raises(ValueError) as e:
        block1.render(
            display_code=False, display_output=False, is_reactive=False
        )
    assert str(e.value) == "You must include either code or output"

    # Check if render works after build() is called
    snapshot("island.txt", block2.render())

    snapshot("island-no-code.txt", block2.render(display_code=False))

    snapshot("island-no-output.txt", block2.render(display_output=False))

    snapshot(
        "island-mimetypes.txt",
        "\n".join(
            [
                block2.render(display_code=False),
                imageBlock.render(display_code=False),
                jsonBlock.render(display_code=False),
                arrayBlock.render(display_code=False),
            ]
        ),
    )


async def test_render_payload():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")
    generator.add_code("mo.md('Payload output')")

    await generator.build()

    payload = generator.render_payload()

    assert payload["schemaVersion"] == 1
    assert payload["appId"] == "main"
    assert len(payload["cells"]) == 2
    assert payload["cells"][0] == {
        "cellId": str(generator._stubs[0]._cell_id),
        "code": "import marimo as mo",
        "outputHtml": "<span></span>",
        "outputMimetype": "text/plain",
        "reactive": True,
        "displayCode": False,
        "displayOutput": True,
    }
    assert payload["cells"][1]["cellId"] == str(generator._stubs[1]._cell_id)
    assert payload["cells"][1]["code"] == "mo.md('Payload output')"
    assert "Payload output" in payload["cells"][1]["outputHtml"]
    assert payload["cells"][1]["outputMimetype"] == "text/markdown"
    assert payload["cells"][1]["reactive"] is True


@pytest.mark.parametrize("from_file", [True, False])
@pytest.mark.parametrize(
    ("header", "dependencies"),
    [
        ("", []),
        (
            '# /// marimo\n# [runtime]\n# sql_output = "auto"\n# ///\n',
            [],
        ),
        (
            (
                '# /// marimo\n# [runtime]\n# sql_output = "auto"\n# ///\n\n'
                '# /// script\n# dependencies = ["requests"]\n# ///\n'
            ),
            ["requests"],
        ),
        ("# /// script\n# dependencies = []\n# ///\n", []),
        ("# /// script\n# dependencies = [\n# ///\n", []),
        (
            script_metadata.dumps(
                {"dependencies": ["desktop; sys_platform != 'emscripten'"]}
            ),
            ["desktop; sys_platform != 'emscripten'"],
        ),
        (
            dedent("""\
                # /// script
                # dependencies = [
                #   "cowsay==6.1",
                #   "rich[jupyter]>=13",
                #   "pyodide-only; sys_platform == 'emscripten'",
                #   "desktop-only; sys_platform != 'emscripten'",
                # ]
                # ///
                """),
            [
                "cowsay==6.1",
                "rich[jupyter]>=13",
                "pyodide-only; sys_platform == 'emscripten'",
                "desktop-only; sys_platform != 'emscripten'",
            ],
        ),
        (
            script_metadata.dumps(
                {
                    "dependencies": [
                        "older-python; python_version < '3.13'",
                        "newer-python; python_version >= '3.13'",
                    ]
                }
            ),
            [
                "older-python; python_version < '3.13'",
                "newer-python; python_version >= '3.13'",
            ],
        ),
    ],
)
def test_render_payload_dependencies(
    tmp_path: Path,
    from_file: bool,
    header: str,
    dependencies: list[str],
) -> None:
    if from_file:
        path = tmp_path / "notebook.py"
        path.write_text(
            header
            + "\n"
            + dedent("""\
                import marimo
                app = marimo.App()

                @app.cell
                def _():
                    import cowsay
                    return
                """),
            encoding="utf-8",
        )
        generator = MarimoIslandGenerator.from_file(str(path))
    else:
        generator = MarimoIslandGenerator._from_ir(
            NotebookSerialization(
                app=AppInstantiation(),
                header=Header(value=header) if header else None,
                cells=[CellDef(code="import cowsay")],
            )
        )

    payload = _parse_payload_from_body(
        generator.render_body(include_payload=True)
    )
    assert payload == {
        "schemaVersion": 1,
        "appId": "main",
        "cells": [stub.to_payload() for stub in generator.stubs],
        **({"dependencies": dependencies} if dependencies else {}),
    }


@pytest.mark.parametrize("from_file", [True, False])
@pytest.mark.parametrize("extension", ["md", "qmd"])
@pytest.mark.parametrize(
    ("frontmatter", "dependencies"),
    [
        ({"title": "Notebook"}, []),
        ({"pyproject": 'dependencies = ["cowsay==6.1"]'}, ["cowsay==6.1"]),
        (
            {
                "pyproject": script_metadata.dumps(
                    {"dependencies": ["cowsay==6.1"]}
                )
            },
            ["cowsay==6.1"],
        ),
        (
            {
                "header": script_metadata.dumps(
                    {"dependencies": ["rich[jupyter]>=13"]}
                )
            },
            ["rich[jupyter]>=13"],
        ),
        (
            {
                "pyproject": 'dependencies = ["cowsay==6.1"]',
                "header": script_metadata.dumps(
                    {"dependencies": ["rich[jupyter]>=13"]}
                ),
            },
            ["cowsay==6.1"],
        ),
        (
            {
                "pyproject": "",
                "header": script_metadata.dumps(
                    {"dependencies": ["rich[jupyter]>=13"]}
                ),
            },
            ["rich[jupyter]>=13"],
        ),
        (
            {
                "pyproject": "dependencies = []",
                "header": script_metadata.dumps(
                    {"dependencies": ["rich[jupyter]>=13"]}
                ),
            },
            [],
        ),
    ],
)
def test_render_payload_markdown_dependencies(
    tmp_path: Path,
    from_file: bool,
    extension: str,
    frontmatter: dict[str, str],
    dependencies: list[str],
) -> None:
    path = tmp_path / f"notebook.{extension}"
    contents = (
        "---\n"
        + yaml.safe_dump(frontmatter)
        + "---\n\n```{python}\nimport cowsay\n```\n"
    )
    if from_file:
        path.write_text(contents, encoding="utf-8")
        generator = MarimoIslandGenerator.from_file(str(path))
    else:
        generator = MarimoIslandGenerator._from_ir(
            convert_from_md_to_marimo_ir(contents, filepath=str(path))
        )

    assert _parse_payload_from_body(
        generator.render_body(include_payload=True)
    ) == {
        "schemaVersion": 1,
        "appId": "main",
        "cells": [stub.to_payload() for stub in generator.stubs],
        **({"dependencies": dependencies} if dependencies else {}),
    }


def test_render_dependency_payload_snapshot() -> None:
    generator = MarimoIslandGenerator._from_ir(
        NotebookSerialization(
            app=AppInstantiation(),
            header=Header(
                value=script_metadata.dumps(
                    {
                        "dependencies": [
                            'cowsay==6.1; sys_platform == "emscripten"',
                            "rich[jupyter]>=13",
                            "desktop; sys_platform != 'emscripten'",
                            "older-python; python_version < '3.13'",
                            "newer-python; python_version >= '3.13'",
                        ]
                    }
                )
            ),
            cells=[CellDef(code="import cowsay")],
        )
    )
    # Shared with the frontend parser test to cover the export contract.
    snapshot(
        "body-dependencies.txt",
        generator.render_body(include_payload=True, include_init_island=False),
    )


def test_render_payload_script_escapes_dependencies() -> None:
    dependencies = ["pkg @ https://example.com/</script>?a=1&b=2"]
    generator = MarimoIslandGenerator._from_ir(
        NotebookSerialization(
            app=AppInstantiation(),
            header=Header(
                value=script_metadata.dumps({"dependencies": dependencies})
            ),
        )
    )

    script = generator.render_payload_script()

    assert script.count("</script>") == 1
    assert "&" not in script
    assert _parse_payload_script(script) == {
        "schemaVersion": 1,
        "appId": "main",
        "cells": [],
        "dependencies": dependencies,
    }


def test_render_payload_preserves_error_output_mimetype():
    generator = MarimoIslandGenerator()
    stub = generator.add_code("0 / 0")
    stub._output = CellOutput.errors(
        [
            MarimoExceptionRaisedError(
                msg="division by zero",
                exception_type="ZeroDivisionError",
                raising_cell=None,
            )
        ]
    )

    payload = generator.render_payload()

    assert (
        payload["cells"][0]["outputMimetype"] == "application/vnd.marimo+error"
    )
    assert "application/vnd.marimo+error" in payload["cells"][0]["outputHtml"]


def test_render_payload_script_escapes_json():
    generator = MarimoIslandGenerator()
    generator.add_code('value = "</script><div>&"')

    script = generator.render_payload_script()
    payload = _parse_payload_script(script)

    assert "</script><div>" not in script
    assert payload["cells"][0]["code"] == 'value = "</script><div>&"'


def test_render_payload_script_escapes_output_html():
    generator = MarimoIslandGenerator()
    stub = generator.add_code("x = 1")
    stub._output = CellOutput(
        channel=CellChannel.OUTPUT,
        mimetype="text/html",
        data="</script><div>&",
    )

    script = generator.render_payload_script()
    payload = _parse_payload_script(script)

    assert "</script><div>" not in script
    assert payload["cells"][0]["outputHtml"] == "</script><div>&"


def test_render_body_omits_payload_by_default():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")

    body = generator.render_body()

    assert ISLANDS_JSON_SCRIPT_TYPE not in body


def test_render_body_can_include_payload():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")

    body = generator.render_body(include_payload=True)
    payload = _parse_payload_from_body(body)

    assert f'<script type="{ISLANDS_JSON_SCRIPT_TYPE}">' in body
    assert payload["schemaVersion"] == 1
    assert payload["appId"] == "main"
    assert payload["cells"][0]["code"] == "import marimo as mo"


def test_render_body_can_omit_payload():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")

    body = generator.render_body(include_payload=False)

    assert ISLANDS_JSON_SCRIPT_TYPE not in body


def test_render_html_can_omit_payload():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")

    html = generator.render_html(include_payload=False)

    assert ISLANDS_JSON_SCRIPT_TYPE not in html


def test_render_payload_uses_configured_reactive_option():
    generator = MarimoIslandGenerator()
    stub = generator.add_code("x = 1", is_reactive=False)

    stub.render(is_reactive=True)

    payload = generator.render_payload()
    assert payload["cells"][0] == {
        "cellId": str(stub._cell_id),
        "code": "",
        "outputHtml": "",
        "outputMimetype": "text/plain",
        "reactive": False,
        "displayCode": False,
        "displayOutput": True,
    }


async def test_render_payload_uses_configured_display_option():
    generator = MarimoIslandGenerator()
    stub = generator.add_code(
        """
        import marimo as mo
        mo.md("Hidden output")
        """,
        display_output=False,
    )
    await generator.build()

    stub.render(display_output=True)

    payload = generator.render_payload()
    assert payload["cells"][0]["outputHtml"] == ""
    assert payload["cells"][0]["displayOutput"] is False


async def test_render_multiline_markdown():
    generator = MarimoIslandGenerator()
    stub = generator.add_code(
        """
        import marimo as mo
        mo.md(
            \"\"\"
            # Hello, Markdown!

            This is a paragsraph.

            ```python3
            mo.md(
                '''
                # Hello, Markdown!

                This is a paragraph.
                '''
            )
            ```
            \"\"\"
        )
        """
    )
    await generator.build()
    snapshot("markdown.txt", stub.render())


async def test_from_file(tmp_path: Path):
    # Create a temporary marimo file
    marimo_file = tmp_path / "temp_marimo_file.py"
    marimo_file.write_text(
        """
import marimo

app = marimo.App()

@app.cell
def __():
    import marimo as mo
    mo.md("# Hello, Marimo!")
    return (mo,)

@app.cell
def __(mo):
    x = 42
    mo.md(f"The answer is {x}")
    return (x,)
        """
    )

    generator = MarimoIslandGenerator.from_file(str(marimo_file))

    # Check if stubs were created correctly
    assert len(generator._stubs) == 2
    assert (
        generator._stubs[0].code.strip()
        == 'import marimo as mo\nmo.md("# Hello, Marimo!")'
    )
    assert (
        generator._stubs[1].code.strip()
        == 'x = 42\nmo.md(f"The answer is {x}")'
    )

    # Build and check outputs
    await generator.build()
    stub1 = generator._stubs[0]
    stub2 = generator._stubs[1]
    assert stub1.output is not None
    assert stub2.output is not None
    assert "Hello, Marimo!" in stub1.output.data
    assert "The answer is 42" in stub2.output.data


async def test_from_file_propagates_filename_to_cells(tmp_path: Path):
    # Regression test for #9391: cells rendered through
    # ``MarimoIslandGenerator.from_file()`` must see ``__file__`` and
    # ``mo.notebook_dir()`` resolve to the notebook source, not to the
    # host process's ``__main__`` (which under installed CLIs is a
    # launcher shim).
    marimo_file = tmp_path / "nb.py"
    marimo_file.write_text(
        """
import marimo

app = marimo.App()

@app.cell
def __():
    import marimo as mo
    return (mo,)

@app.cell
def __(mo):
    mo.md(f"FILE={__file__} | DIR={mo.notebook_dir()}")
    return ()
        """
    )

    generator = MarimoIslandGenerator.from_file(str(marimo_file))
    await generator.build()

    captured = generator._stubs[1].output
    assert captured is not None
    data = captured.data
    assert str(marimo_file) in data, (
        f"expected __file__ to resolve to {marimo_file}, got: {data}"
    )
    assert str(marimo_file.parent) in data, (
        f"expected notebook_dir() to resolve to {marimo_file.parent}, got: {data}"
    )


async def test_from_file_resolves_relative_path_at_capture_time(
    tmp_path: Path,
) -> None:
    # Companion to ``test_from_file_propagates_filename_to_cells``:
    # passing a relative path to ``from_file`` should snapshot the
    # absolute path immediately, so a ``chdir`` between ``from_file``
    # and ``build`` cannot change which file cells see.
    import os

    nb_dir = tmp_path / "notebooks"
    nb_dir.mkdir()
    marimo_file = nb_dir / "nb.py"
    marimo_file.write_text(
        """
import marimo

app = marimo.App()

@app.cell
def __():
    import marimo as mo
    return (mo,)

@app.cell
def __(mo):
    mo.md(f"FILE={__file__}")
    return ()
        """
    )

    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()

    original_cwd = os.getcwd()
    try:
        os.chdir(nb_dir)
        generator = MarimoIslandGenerator.from_file("nb.py")
        # Move to an unrelated directory before ``build`` runs.
        os.chdir(other_dir)
        await generator.build()
    finally:
        os.chdir(original_cwd)

    captured = generator._stubs[1].output
    assert captured is not None
    data = captured.data
    assert str(marimo_file) in data, (
        f"expected __file__ to resolve to {marimo_file}, got: {data}"
    )
    # And the path shouldn't accidentally resolve under ``other_dir``.
    assert str(other_dir / "nb.py") not in data


async def test_from_ir_builds_notebook_serialization() -> None:
    notebook = _notebook(
        [
            CellDef(code="import marimo as mo"),
            CellDef(code='mo.md("# Hello, IR!")'),
        ],
    )

    generator = MarimoIslandGenerator._from_ir(notebook, app_id="page-a")
    stubs = generator.stubs

    assert len(stubs) == 2
    assert stubs[0].code == "import marimo as mo"
    assert stubs[1].code == 'mo.md("# Hello, IR!")'
    body_html = generator.render_body(include_init_island=False)
    assert 'data-app-id="page-a"' in body_html
    for cell_id in generator._app.cell_manager.cell_ids():
        assert f'data-cell-id="{cell_id}"' in body_html

    await generator.build()

    stub = generator.stubs[1]
    assert stub.output is not None
    assert "Hello, IR!" in stub.output.data


def test_stubs_returns_read_only_snapshot() -> None:
    generator = MarimoIslandGenerator()
    generator.add_code("x = 1")

    stubs = generator.stubs
    assert len(stubs) == 1
    assert stubs[0].code == "x = 1"

    generator.add_code("y = 2")
    assert len(stubs) == 1
    assert len(generator.stubs) == 2


def test_from_ir_type_hints_resolve() -> None:
    hints = get_type_hints(MarimoIslandGenerator._from_ir)

    assert hints["notebook"] is NotebookSerialization
    assert hints["return"] is MarimoIslandGenerator


def test_from_ir_applies_display_code_to_stubs() -> None:
    notebook = _notebook([CellDef(code="x = 1")])

    generator = MarimoIslandGenerator._from_ir(
        notebook,
        display_code=True,
    )

    html = generator.stubs[0].render()
    assert "<marimo-cell-code hidden>" not in html
    assert "x = 1" in html


def test_from_ir_preserves_app_config() -> None:
    notebook = _notebook(
        [],
        options={"width": "medium", "app_title": "IR App"},
    )

    generator = MarimoIslandGenerator._from_ir(notebook)

    body_html = generator.render_body()
    assert 'style="margin: auto; max-width: 1110px;"' in body_html

    html = generator.render_html()
    assert "<title> IR App </title>" in html


def test_from_ir_sanitizes_markdown_app_config() -> None:
    notebook = _notebook(
        [],
        options={"width": "medium", "author": "Marimo"},
        filename="notebook.md",
    )

    generator = MarimoIslandGenerator._from_ir(notebook)

    body_html = generator.render_body()
    assert 'style="margin: auto; max-width: 1110px;"' in body_html


async def test_from_ir_propagates_ir_filename_to_cells(tmp_path: Path) -> None:
    notebook_file = tmp_path / "nb.py"
    notebook_file.write_text("")
    notebook = _notebook(
        [
            CellDef(code="import marimo as mo"),
            CellDef(
                code=('mo.md(f"FILE={__file__} | DIR={mo.notebook_dir()}")')
            ),
        ],
        filename=str(notebook_file),
    )

    generator = MarimoIslandGenerator._from_ir(notebook)
    await generator.build()

    captured = generator.stubs[1].output
    assert captured is not None
    data = captured.data
    assert str(notebook_file) in data, (
        f"expected __file__ to resolve to {notebook_file}, got: {data}"
    )
    assert str(notebook_file.parent) in data, (
        f"expected notebook_dir() to resolve to {notebook_file.parent}, "
        f"got: {data}"
    )


async def test_from_ir_resolves_relative_path_at_capture_time(
    tmp_path: Path,
) -> None:
    import os

    notebook_dir = tmp_path / "notebooks"
    notebook_dir.mkdir()
    notebook_file = notebook_dir / "nb.py"
    notebook_file.write_text("")
    notebook = _notebook(
        [
            CellDef(code="import marimo as mo"),
            CellDef(code='mo.md(f"FILE={__file__}")'),
        ],
    )
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()

    original_cwd = os.getcwd()
    try:
        os.chdir(notebook_dir)
        generator = MarimoIslandGenerator._from_ir(notebook, filepath="nb.py")
        os.chdir(other_dir)
        await generator.build()
    finally:
        os.chdir(original_cwd)

    captured = generator.stubs[1].output
    assert captured is not None
    data = captured.data
    assert str(notebook_file) in data, (
        f"expected __file__ to resolve to {notebook_file}, got: {data}"
    )
    assert str(other_dir / "nb.py") not in data


async def test_from_ir_filepath_overrides_ir_filename(
    tmp_path: Path,
) -> None:
    ir_file = tmp_path / "ir.py"
    source_file = tmp_path / "source.ipynb"
    ir_file.write_text("")
    source_file.write_text("")
    notebook = _notebook(
        [
            CellDef(code="import marimo as mo"),
            CellDef(
                code=('mo.md(f"FILE={__file__} | DIR={mo.notebook_dir()}")')
            ),
        ],
        filename=str(ir_file),
    )

    generator = MarimoIslandGenerator._from_ir(
        notebook, filepath=str(source_file)
    )
    await generator.build()

    captured = generator.stubs[1].output
    assert captured is not None
    data = captured.data
    assert str(source_file) in data, (
        f"expected __file__ to resolve to {source_file}, got: {data}"
    )
    assert str(source_file.parent) in data, (
        f"expected notebook_dir() to resolve to {source_file.parent}, "
        f"got: {data}"
    )
    assert str(ir_file) not in data


async def test_from_ir_preserves_disabled_cell_config() -> None:
    notebook = _notebook(
        [
            CellDef(code="'disabled output'", options={"disabled": True}),
            CellDef(code="'active output'"),
        ],
    )

    generator = MarimoIslandGenerator._from_ir(notebook)

    body_html = generator.render_body(include_init_island=False)
    assert 'data-reactive="false"' in body_html
    assert 'data-reactive="true"' in body_html

    await generator.build()

    disabled_stub = generator.stubs[0]
    active_stub = generator.stubs[1]
    assert disabled_stub.output is None
    assert active_stub.output is not None
    assert "active output" in active_stub.output.data


async def test_from_ir_marks_transitively_disabled_cells_static() -> None:
    notebook = _notebook(
        [
            CellDef(code="x = 1", options={"disabled": True}),
            CellDef(code="x + 1"),
        ],
    )

    generator = MarimoIslandGenerator._from_ir(notebook)

    rendered = [stub.render() for stub in generator.stubs]
    assert all('data-reactive="false"' in html for html in rendered)
    assert "x%20%2B%201" not in rendered[1]

    await generator.build()

    assert generator.stubs[0].output is None
    assert generator.stubs[1].output is None


def test_render_head():
    generator = MarimoIslandGenerator()
    head_html = generator.render_head()

    assert (
        '<script type="module" src="https://cdn.jsdelivr.net/npm/@marimo-team/islands@'
        in head_html
    )
    assert (
        'href="https://cdn.jsdelivr.net/npm/@marimo-team/islands@' in head_html
    )
    assert (
        '<link rel="preconnect" href="https://fonts.googleapis.com" />'
        in head_html
    )
    assert 'href="https://cdn.jsdelivr.net/npm/katex@' in head_html

    snapshot("header.txt", head_html.replace(__version__, "0.0.0"))


def test_render_init_island():
    generator = MarimoIslandGenerator()
    init_island = generator.render_init_island()

    assert "<marimo-island" in init_island
    assert 'data-reactive="false"' in init_island
    assert "Initializing..." in init_island


def test_render_body():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")
    generator.add_code("mo.md('Hello, World!')")

    body_html = generator.render_body()

    assert "<marimo-island" in body_html
    assert 'data-reactive="true"' in body_html
    assert "Hello%2C%20World!" in body_html
    assert "Initializing..." in body_html  # Check for init island

    # Test without init island
    body_html_no_init = generator.render_body(include_init_island=False)
    assert "Initializing..." not in body_html_no_init


async def test_render_html():
    generator = MarimoIslandGenerator()
    generator.add_code("import marimo as mo")
    generator.add_code("mo.md('Hello, HTML!')")

    html = generator.render_html()

    assert "<!doctype html>" in html
    assert '<html lang="en">' in html
    assert "<head>" in html
    assert "<body>" in html
    assert "Hello%2C%20HTML!" in html
    snapshot("html.txt", html.replace(__version__, "0.0.0"))
    snapshot(
        "html-payload.txt",
        generator.render_html(include_payload=True).replace(
            __version__, "0.0.0"
        ),
    )


def test_app_config():
    generator = MarimoIslandGenerator()
    generator._config = _AppConfig(width="medium", app_title="Test App")

    body_html = generator.render_body()
    assert 'style="margin: auto; max-width: 1110px;"' in body_html

    html = generator.render_html()
    assert "<title> Test App </title>" in html


@pytest.mark.parametrize("from_file", [False, True])
@pytest.mark.parametrize(
    ("level", "max_width"),
    [
        ("user", "740px"),
        ("project", "1110px"),
        ("notebook", "none"),
        ("environment", "740px"),
    ],
)
def test_islands_resolve_notebook_width(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    from_file: bool,
    level: str,
    max_width: str,
) -> None:
    from marimo._ast.load import read_notebook
    from marimo._config.utils import get_user_config_path

    home = tmp_path / "home"
    project = home / "project"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("MARIMO_DISPLAY_NOTEBOOK_WIDTH", raising=False)
    (home / ".marimo.toml").write_text(
        '[display]\nnotebook_width = "compact"\n'
    )
    if level != "user":
        (project / "pyproject.toml").write_text(
            '[tool.marimo.display]\nnotebook_width = "medium"\n'
        )
    header = (
        '# /// marimo\n# [display]\n# notebook_width = "full"\n# ///\n'
        if level in ("notebook", "environment")
        else ""
    )
    path = project / "notebook.py"
    path.write_text(header + "import marimo\napp = marimo.App()\n")
    if level == "environment":
        monkeypatch.setenv("MARIMO_DISPLAY_NOTEBOOK_WIDTH", "compact")
    get_user_config_path.cache_clear()
    try:
        if from_file:
            generator = MarimoIslandGenerator.from_file(str(path))
        else:
            notebook = read_notebook(str(path))
            assert notebook is not None
            generator = MarimoIslandGenerator._from_ir(notebook)
        assert f"max-width: {max_width};" in generator.render_body(
            include_init_island=False
        )
    finally:
        get_user_config_path.cache_clear()
