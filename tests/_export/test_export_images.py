# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest

from marimo._export._limits import MAX_VIRTUAL_FILE_INLINE_BYTES
from marimo._export._nbconvert import inline_pdf_assets
from marimo._export.file import export_html, export_pdf
from marimo._export.requests import (
    HTMLFileExportRequest,
    NotebookExecutionOptions,
    PDFFileExportRequest,
)
from marimo._schemas.export_options import HTMLExportOptions, PDFExportOptions
from marimo._utils.marimo_path import MarimoPath
from tests._server.templates.utils import parse_mount_config

if TYPE_CHECKING:
    from pathlib import Path


def test_pdf_assets_skip_oversized_files_without_reading(
    tmp_path: Path,
) -> None:
    public = tmp_path / "public"
    public.mkdir()
    size = MAX_VIRTUAL_FILE_INLINE_BYTES + 1
    with (public / "large.png").open("wb") as image:
        image.truncate(size)
    html = (
        '<img src="public/large.png">'
        f'<video src="./@file/{size}-large.mp4"></video>'
    )
    read_virtual = Mock()
    with patch("pathlib.Path.read_bytes") as read_public:
        result = inline_pdf_assets(
            html, str(tmp_path / "notebook.py"), file_reader=read_virtual
        )

    read_public.assert_not_called()
    read_virtual.assert_not_called()
    message = (
        f"File too large to inline ({size} bytes, "
        f"limit {MAX_VIRTUAL_FILE_INLINE_BYTES})"
    )
    encoded = base64.b64encode(message.encode()).decode()
    assert result == (
        '<img src="public/large.png">'
        f'<video src="data:text/plain;base64,{encoded}"></video>'
    )


@pytest.fixture
def image_notebook(tmp_path: Path) -> Path:
    public = tmp_path / "public"
    public.mkdir()
    (public / "image.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
        '<rect width="20" height="20" fill="blue"/></svg>'
    )
    notebook = tmp_path / "images.py"
    notebook.write_text("""import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    return (mo,)

@app.cell
def _(mo):
    mo.md("![markdown](public/image.svg)")
    return

@app.cell
def _(mo):
    mo.image("./public/image.svg", alt="standalone")
    return

@app.cell
def _(mo):
    mo.vstack([mo.image("public/image.svg", alt="stacked")])
    return

@app.cell
def _(mo):
    _name = "dynamic"
    mo.md(f"![{_name}](public/image.svg)")
    return
""")
    return notebook


async def test_html_export_inlines_rendered_markdown_images(
    image_notebook: Path,
) -> None:
    result = await export_html(
        HTMLFileExportRequest(
            path=MarimoPath(image_notebook),
            options=HTMLExportOptions(files=(), include_code=True),
            execution=NotebookExecutionOptions(cli_args={}, argv=None),
        )
    )
    assert not result.did_error
    cells = parse_mount_config(result.text)["session"]["cells"]
    outputs = [cell["outputs"][0]["data"] for cell in cells[1:]]
    encoded = base64.b64encode(
        (image_notebook.parent / "public" / "image.svg").read_bytes()
    ).decode()
    for output in outputs:
        html = next(iter(output.values()))
        assert f"data:image/svg+xml;base64,{encoded}" in html
        assert "public/image.svg" not in html


@pytest.mark.requires("nbformat", "nbconvert")
@pytest.mark.parametrize("include_outputs", [True, False])
async def test_webpdf_inlines_images_relative_to_notebook(
    image_notebook: Path, include_outputs: bool
) -> None:
    from bs4 import BeautifulSoup

    with (
        patch("marimo._export.exporter.require_export_dependencies"),
        patch(
            "marimo._export._nbconvert._print_webpdf", return_value=b"pdf"
        ) as print_pdf,
    ):
        result = await export_pdf(
            PDFFileExportRequest(
                path=MarimoPath(image_notebook),
                options=PDFExportOptions(
                    preset="document", include_inputs=False, webpdf=True
                ),
                execution=(
                    NotebookExecutionOptions(cli_args={}, argv=None)
                    if include_outputs
                    else None
                ),
            )
        )

    assert result is not None
    assert not result.did_error
    html = BeautifulSoup(print_pdf.call_args.args[0], "html.parser")
    images = html.find_all("img")
    assert [image["alt"] for image in images] == (
        ["markdown", "standalone", "stacked", "dynamic"]
        if include_outputs
        else ["markdown"]
    )
    expected = (image_notebook.parent / "public" / "image.svg").read_bytes()
    for image in images:
        prefix, encoded = image["src"].split(",", 1)
        assert prefix == "data:image/svg+xml;base64"
        assert base64.b64decode(encoded) == expected


@pytest.mark.requires("nbformat", "nbconvert")
@pytest.mark.parametrize("session_scoped", [False, True])
def test_webpdf_resolves_virtual_images(
    monkeypatch: pytest.MonkeyPatch,
    session_scoped: bool,
) -> None:
    import nbformat

    from marimo._export._nbconvert import _render_webpdf
    from marimo._runtime.virtual_file import (
        InMemoryStorage,
        VirtualFileStorageManager,
    )

    storage = InMemoryStorage()
    storage.store("image.svg", b"<svg/>")
    monkeypatch.setattr(VirtualFileStorageManager(), "storage", storage)
    notebook = nbformat.v4.new_notebook(
        cells=[
            nbformat.v4.new_code_cell(
                outputs=[
                    nbformat.v4.new_output(
                        "display_data",
                        data={"text/html": '<img src="./@file/6-image.svg">'},
                    )
                ]
            )
        ]
    )
    with patch(
        "marimo._export._nbconvert._print_webpdf", return_value=b"pdf"
    ) as print_pdf:
        if session_scoped:
            reader = Mock(side_effect=KeyError("image.svg"))
            assert (
                _render_webpdf(
                    notebook, include_inputs=False, file_reader=reader
                )
                == b"pdf"
            )
            reader.assert_called_once_with("image.svg", 6)
        else:
            assert _render_webpdf(notebook, include_inputs=False) == b"pdf"

    html = print_pdf.call_args.args[0]
    assert ('src="data:image/svg+xml;base64,PHN2Zy8+"' in html) == (
        not session_scoped
    )
    assert ("./@file/6-image.svg" in html) == session_scoped
