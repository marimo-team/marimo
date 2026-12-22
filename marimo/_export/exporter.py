# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import base64
import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from marimo import _loggers
from marimo._ast.names import DEFAULT_CELL_NAME
from marimo._config.config import merge_config_dict
from marimo._config.config_schema import MarimoConfig
from marimo._config.deprecations import (
    app_config_patch,
    normalize_deprecated_config,
)
from marimo._config.notebook import read_notebook_config
from marimo._config.schema_utils import config_leaf_types
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._convert.common.dom_traversal import (
    replace_public_files_with_data_uris,
    replace_virtual_files_with_data_uris,
)
from marimo._convert.common.filename import (
    get_download_filename,
    get_filename,
)
from marimo._convert.converters import MarimoConvert
from marimo._convert.ipynb.from_ir import (
    convert_from_ir_to_ipynb,
)
from marimo._convert.markdown.flavor import (
    markdown_output_filename,
    normalize_markdown_flavor,
)
from marimo._convert.script import convert_from_ir_to_script
from marimo._export._limits import MAX_VIRTUAL_FILE_INLINE_BYTES
from marimo._export._nbconvert import (
    _nbconvert_tag_remove_config,
    _render_webpdf,
    inline_pdf_assets,
    print_pdf,
    run_playwright_on_html,
)
from marimo._export._status import emit_pdf_export_status
from marimo._export.dependencies import require_export_dependencies
from marimo._export.requests import (
    ExportResult,
    HTMLExportRequest,
    IPYNBExportRequest,
    MarkdownExportRequest,
    PDFExportRequest,
    ScriptExportRequest,
    WASMExportRequest,
)
from marimo._messaging.mimetypes import KnownMimeType
from marimo._messaging.notification import ModelOpen
from marimo._runtime.virtual_file import VirtualFileReader, read_virtual_file
from marimo._schemas.export_options import IPYNBExportOptions
from marimo._schemas.notebook import NotebookV1
from marimo._schemas.session import NotebookSessionV1
from marimo._server.tokens import SkewProtectionToken
from marimo._templates import (
    static_notebook_template,
    wasm_notebook_template,
)
from marimo._utils import async_path
from marimo._utils.asyncio_utils import run_on_proactor_loop
from marimo._utils.code import hash_code
from marimo._utils.data_uri import build_data_url
from marimo._utils.marimo_path import MarimoPath
from marimo._utils.mime import guess_mime_type
from marimo._utils.paths import marimo_package_path, notebook_output_dir
from marimo._version import __version__

if TYPE_CHECKING:
    from collections.abc import Iterator

LOGGER = _loggers.marimo_logger()

# Root directory for static assets
ROOT = (marimo_package_path() / "_static").resolve()

VIRTUAL_FILE_ALLOWED_ATTRIBUTES = {"src"}
VIRTUAL_FILE_ALLOWED_TAGS = {"img", "audio", "video"}


def export_script(request: ScriptExportRequest) -> ExportResult:
    return ExportResult(
        contents=convert_from_ir_to_script(request.notebook),
        download_filename=get_download_filename(
            request.notebook.filename, "script.py"
        ),
        did_error=False,
    )


def export_markdown(request: MarkdownExportRequest) -> ExportResult:
    source_filename = (
        request.options.source_filename or request.notebook.filename
    )
    export_filename = request.options.filename or source_filename
    flavor = normalize_markdown_flavor(
        request.options.flavor,
        filename=export_filename or "notebook.md",
    )
    return ExportResult(
        contents=MarimoConvert.from_ir(request.notebook).to_markdown(
            filename=source_filename,
            flavor=flavor,
        ),
        download_filename=markdown_output_filename(export_filename, flavor),
        did_error=False,
    )


def _wasm_config_overrides(
    request: WASMExportRequest, config: MarimoConfig
) -> dict[str, Any]:
    # Pin only values that would change when source settings are read again.
    try:
        metadata = read_notebook_config(request.code)
    except (ValueError, TypeError):
        metadata = {}
    source = normalize_deprecated_config(
        merge_config_dict(
            app_config_patch(request.app_config.explicit_dict()), metadata
        )
    )
    leaves = config_leaf_types(MarimoConfig)

    def conflicts(
        source: dict[str, Any],
        resolved: dict[str, Any],
        path: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        overrides = {}
        for key, value in source.items():
            if key not in resolved or value == resolved[key]:
                continue
            if (
                isinstance(value, dict)
                and isinstance(resolved[key], dict)
                and (*path, key) not in leaves
            ):
                nested = conflicts(value, resolved[key], (*path, key))
                if nested:
                    overrides[key] = nested
            else:
                overrides[key] = resolved[key]
        return overrides

    return conflicts(source, config.to_dict())


class Exporter:
    # Virtual file URL format constants
    _VIRTUAL_FILE_PATTERN = "./@file/"
    _VIRTUAL_FILE_PREFIX_WITH_SLASH = "/@file/"

    def __init__(
        self, *, file_reader: VirtualFileReader = read_virtual_file
    ) -> None:
        self._file_reader = file_reader

    def export_as_html(
        self,
        request: HTMLExportRequest,
    ) -> tuple[str, str]:
        index_html = get_html_contents()
        filename = get_filename(request.filename)

        # Configure notebook with display and sharing settings
        config = copy.deepcopy(request.config)

        # Serialize notebook state
        session_snapshot = copy.deepcopy(request.snapshot.session)
        notebook_snapshot = copy.deepcopy(request.snapshot.notebook)

        # Replace virtual files in HTML outputs with data URIs
        session_snapshot, replaced_files = self._inline_virtual_files(
            session_snapshot
        )

        # Inline references to files in the notebook's `public/` folder so
        # the exported HTML is self-contained. Without this, `mo.md` images
        # like `![alt](public/image.png)` break when the HTML is opened
        # outside the notebook's directory.
        public_dir = Path(filename).resolve().parent / "public"
        self._inline_public_files(session_snapshot, public_dir)

        app_code = request.app_code

        # Prepare code for export
        code = self._prepare_code(
            request.options.include_code,
            app_code,
            notebook_snapshot,
            session_snapshot,
        )

        # Build fallback virtual_files dict for files not in HTML outputs.
        # Widget ESM referenced only by model notifications (e.g. a
        # composed child never displayed on its own) appears in no HTML
        # output, so the inline pass above cannot see it.
        model_notifications = list(request.snapshot.model_notifications)
        esm_urls = [
            self._normalize_virtual_file_url(n.message.esm_spec.url)
            for n in model_notifications
            if isinstance(n.message, ModelOpen)
            and n.message.esm_spec is not None
        ]
        virtual_files = self._build_virtual_files_dict(
            [*request.options.files, *esm_urls],
            replaced_files,
            max_inline_bytes=MAX_VIRTUAL_FILE_INLINE_BYTES,
        )

        # Generate final HTML
        code_hash = hash_code(app_code)
        html = static_notebook_template(
            html=index_html,
            user_config=config,
            config=config,
            config_overrides={},
            server_token=SkewProtectionToken("static"),
            app_config=request.app_config,
            filepath=filename,
            code=code,
            code_hash=code_hash,
            session_snapshot=session_snapshot,
            notebook_snapshot=notebook_snapshot,
            files=virtual_files,
            layout=request.layout,
            model_notifications=model_notifications,
            asset_url=request.options.asset_url,
        )

        download_filename = get_download_filename(filename, "html")
        return html, download_filename

    @staticmethod
    def _iter_html_data_strings(
        session_snapshot: NotebookSessionV1,
    ) -> Iterator[tuple[dict[str, Any], str, str]]:
        """Yield (output_data_dict, mime_type, data) for rendered HTML outputs.

        `mo.md` emits rendered HTML with a `text/markdown` MIME type.
        Only these HTML-bearing outputs are returned: non-HTML mime entries (e.g.
        `text/plain`, `application/json`) must not be HTML-parsed, since
        their content is opaque to the attribute-replacement logic.
        """
        for cell in session_snapshot["cells"]:
            for output in cell["outputs"]:
                if output["type"] != "data":
                    continue
                for mime_type, data in output["data"].items():
                    if mime_type not in {"text/html", "text/markdown"}:
                        continue
                    if isinstance(data, str):
                        yield output["data"], mime_type, data

    def _inline_virtual_files(
        self, session_snapshot: NotebookSessionV1
    ) -> tuple[NotebookSessionV1, set[str]]:
        """Replace virtual file URLs with data URIs in session outputs.

        Returns:
            Tuple of (modified_snapshot, set_of_replaced_files)
        """
        replaced_files: set[str] = set()

        for data_dict, mime_type, data in self._iter_html_data_strings(
            session_snapshot
        ):
            if self._VIRTUAL_FILE_PATTERN not in data:
                continue
            processed, files = replace_virtual_files_with_data_uris(
                data,
                file_reader=self._file_reader,
                allowed_tags=VIRTUAL_FILE_ALLOWED_TAGS,
                allowed_attributes=VIRTUAL_FILE_ALLOWED_ATTRIBUTES,
                max_inline_bytes=MAX_VIRTUAL_FILE_INLINE_BYTES,
            )
            replaced_files.update(files)
            data_dict[mime_type] = processed

        return session_snapshot, replaced_files

    def _inline_public_files(
        self,
        session_snapshot: NotebookSessionV1,
        public_dir: Path,
    ) -> None:
        """Replace `public/`-prefixed file paths in HTML outputs with data URIs.

        Mutates `session_snapshot` in-place.
        """
        if not public_dir.exists():
            return

        for data_dict, mime_type, data in self._iter_html_data_strings(
            session_snapshot
        ):
            if "public/" not in data:
                continue
            processed, _ = replace_public_files_with_data_uris(
                data,
                public_dir=public_dir,
                max_inline_bytes=MAX_VIRTUAL_FILE_INLINE_BYTES,
            )
            data_dict[mime_type] = processed

    def _prepare_code(
        self,
        include_code: bool,
        app_code: str,
        notebook_snapshot: NotebookV1,
        session_snapshot: NotebookSessionV1,
    ) -> str:
        """Prepare code for export, optionally clearing it."""
        if not include_code:
            # Clear code and console outputs
            for nb_cell in notebook_snapshot["cells"]:
                nb_cell["code"] = ""
                nb_cell["name"] = DEFAULT_CELL_NAME
            for snapshot_cell in session_snapshot["cells"]:
                snapshot_cell["console"] = []
                for output in snapshot_cell["outputs"]:
                    output.pop("code", None)
            return ""

        return app_code

    def _normalize_virtual_file_url(self, url: str) -> str:
        """Normalize virtual file URL format from /@file/ to ./@file/."""
        if url.startswith(self._VIRTUAL_FILE_PATTERN):
            return url
        return url.replace(
            self._VIRTUAL_FILE_PREFIX_WITH_SLASH,
            self._VIRTUAL_FILE_PATTERN,
            1,
        )

    def _build_virtual_files_dict(
        self,
        file_urls: list[str],
        replaced_files: set[str],
        max_inline_bytes: int | None = None,
    ) -> dict[str, str]:
        """Build dict of virtual files not already inlined in HTML.

        Args:
            file_urls: List of virtual file URLs from request
            replaced_files: Set of URLs already replaced in HTML outputs
            max_inline_bytes: Maximum file size in bytes to inline.
                Files larger than this are skipped. None means no limit.

        Returns:
            Dict mapping file URLs to data URIs
        """
        virtual_files: dict[str, str] = {}

        for file_url in file_urls:
            # Skip files already replaced in HTML outputs
            normalized_url = self._normalize_virtual_file_url(file_url)
            if normalized_url in replaced_files:
                LOGGER.debug(
                    "Skipping virtual file %s (already inlined in HTML)",
                    file_url,
                )
                continue

            # Process virtual file URLs. Export requests use `/@file/`,
            # while runtime-created virtual files use the relative
            # `./@file/` form.
            if not file_url.startswith(
                (
                    self._VIRTUAL_FILE_PREFIX_WITH_SLASH,
                    self._VIRTUAL_FILE_PATTERN,
                )
            ):
                continue

            data_uri = self._read_virtual_file_as_data_uri(
                file_url, max_inline_bytes=max_inline_bytes
            )
            if data_uri:
                virtual_files[normalized_url.removeprefix(".")] = data_uri

        return virtual_files

    def _read_virtual_file_as_data_uri(
        self,
        file_url: str,
        max_inline_bytes: int | None = None,
    ) -> str | None:
        """Read a virtual file and convert it to a data URI.

        Args:
            file_url: Virtual file URL in `/@file/{byte_length}-{filename}`
                or `./@file/{byte_length}-{filename}` format.
            max_inline_bytes: Maximum file size in bytes to inline.
                Files larger than this are skipped. None means no limit.

        Returns:
            Data URI string, or None if file cannot be read
        """
        # Extract byte_length and filename from either URL form.
        if file_url.startswith(self._VIRTUAL_FILE_PATTERN):
            virtual_file = file_url[len(self._VIRTUAL_FILE_PATTERN) :]
        elif file_url.startswith(self._VIRTUAL_FILE_PREFIX_WITH_SLASH):
            virtual_file = file_url[
                len(self._VIRTUAL_FILE_PREFIX_WITH_SLASH) :
            ]
        else:
            LOGGER.warning("Invalid virtual file URL in export: %s", file_url)
            return None

        try:
            byte_length_str, basename = virtual_file.split("-", 1)
            byte_length = int(byte_length_str)
        except Exception as e:
            LOGGER.warning(
                "Invalid virtual file URL in export: %s. Error: %s",
                file_url,
                e,
            )
            return None

        if max_inline_bytes is not None and byte_length > max_inline_bytes:
            LOGGER.info(
                "Skipping virtual file %s (%d bytes exceeds"
                " %d byte inline limit)",
                file_url,
                byte_length,
                max_inline_bytes,
            )
            return None

        try:
            buffer_contents = self._file_reader(basename, byte_length)
        except Exception as e:
            LOGGER.warning(
                "File not found in export: %s. Error: %s", file_url, e
            )
            return None

        mime_type = guess_mime_type(basename) or "text/plain"
        return build_data_url(
            cast(KnownMimeType, mime_type),
            base64.b64encode(buffer_contents),
        )

    def export_as_ipynb(
        self,
        request: IPYNBExportRequest,
    ) -> str:
        """Export notebook as .ipynb, optionally including outputs if session_view provided."""
        require_export_dependencies("ipynb", "for IPYNB export")
        return convert_from_ir_to_ipynb(
            request.app,
            sort_mode=request.options.sort_mode,
            session_view=request.session_view,
        )

    def export_as_wasm(
        self,
        request: WASMExportRequest,
    ) -> tuple[str, str]:
        """Export notebook as a WASM-powered standalone HTML file."""
        index_html = get_html_contents()
        filename = get_filename(request.filename)

        config = copy.deepcopy(request.config)
        # Remove autosave
        config.save.autosave = "off"

        overrides = _wasm_config_overrides(request, config)
        html = wasm_notebook_template(
            html=index_html,
            version=__version__,
            filename=filename,
            mode=request.options.mode,
            user_config=config,
            config=config,
            config_overrides=overrides,
            wasm_config_overrides=overrides,
            app_config=request.app_config,
            code=request.code,
            asset_url=request.options.asset_url,
            show_code=request.options.show_code,
            pyodide_index_url=request.options.runtime.pyodide_index_url,
            pyodide_lockfile_url=request.options.runtime.pyodide_lockfile_url,
            pypi_index_url=request.options.runtime.pypi_index_url,
            layout=request.layout,
            session_snapshot=request.session_snapshot,
            notebook_snapshot=request.notebook_snapshot,
        )

        download_filename = get_download_filename(filename, "wasm.html")

        return html, download_filename

    def export_as_pdf(
        self,
        request: PDFExportRequest,
    ) -> bytes | None:
        """Export notebook as a PDF.

        Args:
            request: Notebook data, PDF options, and optional rendered outputs.

        Returns:
            PDF data
        """
        # We check for all dependencies upfront since standard export failing
        # falls back to webpdf (which requires playwright).
        # We don't want users to reinstall again after the first failure.
        # Webpdf is generally more resilient to errors than standard export.
        require_export_dependencies("pdf", "for PDF export")

        ipynb_json_str = self.export_as_ipynb(
            IPYNBExportRequest(
                app=request.app,
                options=IPYNBExportOptions(sort_mode="top-down"),
                session_view=request.session_view,
            )
        )

        import nbformat

        notebook = nbformat.reads(ipynb_json_str, as_version=4)  # type: ignore[no-untyped-call]
        if request.png_fallbacks:
            from marimo._export._nbformat_png_fallbacks import (
                inject_png_fallbacks_into_notebook,
            )

            inject_png_fallbacks_into_notebook(
                notebook,
                png_fallbacks=request.png_fallbacks,
            )

        # Try standard PDF export first (requires pandoc + TeX)
        # and fall back to webpdf if it fails
        from nbconvert.utils.exceptions import (  # type: ignore[import-not-found]
            ConversionException,
        )
        from nbconvert.utils.pandoc import (  # type: ignore[import-not-found]
            PandocMissing,
        )

        def _emit_webpdf_fallback_status() -> None:
            emit_pdf_export_status(
                request.status_callback,
                phase="render_fallback",
                message=(
                    "standard PDF export failed; falling back to WebPDF..."
                ),
            )

        if not request.options.webpdf:
            try:
                from nbconvert import (  # type: ignore[import-not-found]
                    PDFExporter,
                )

                emit_pdf_export_status(
                    request.status_callback,
                    phase="render",
                    message="rendering PDF via standard exporter...",
                )
                exporter = PDFExporter(  # type: ignore[no-untyped-call]
                    config=_nbconvert_tag_remove_config(),
                )
                exporter.exclude_input = not request.options.include_inputs
                pdf_data, _resources = exporter.from_notebook_node(notebook)  # type: ignore[no-untyped-call]
                if isinstance(pdf_data, bytes):
                    return pdf_data
                LOGGER.error("PDF data is not bytes: %s", pdf_data)
                return None
            except OSError as e:
                # LatexFailed (IOError) or xelatex not on PATH
                _emit_webpdf_fallback_status()
                LOGGER.info(
                    "Standard PDF export failed, falling back to webpdf: %s",
                    e,
                )
            except (PandocMissing, ConversionException) as e:
                _emit_webpdf_fallback_status()
                LOGGER.info(
                    "Standard PDF export failed, falling back to webpdf: %s",
                    e,
                )
            except Exception as e:
                _emit_webpdf_fallback_status()
                LOGGER.error(
                    "Standard PDF export failed, falling back to webpdf.",
                    exc_info=e,
                )

        emit_pdf_export_status(
            request.status_callback,
            phase="render",
            message="rendering PDF via WebPDF...",
        )
        pdf_data = _render_webpdf(
            notebook,
            request.options.include_inputs,
            request.app.filename,
            file_reader=self._file_reader,
        )

        if not isinstance(pdf_data, bytes):
            LOGGER.error("PDF data is not bytes: %s", pdf_data)
            return None
        return pdf_data

    async def export_as_slides_pdf(
        self,
        request: PDFExportRequest,
    ) -> bytes | None:
        """Export a slides notebook as PDF using reveal.js + Playwright.

        Converts to iPynb with Jupyter slideshow metadata, renders to
        reveal.js HTML via nbconvert's SlidesExporter, then uses
        Playwright (async API) to print to PDF via ?print-pdf mode.

        Must be called from an async context since Playwright's async API
        is required when running inside an asyncio event loop.

        Args:
            request: Notebook data, PDF options, and optional rendered outputs.

        Returns:
            PDF data
        """
        require_export_dependencies("pdf", "for PDF export")

        ipynb_json_str = self.export_as_ipynb(
            IPYNBExportRequest(
                app=request.app,
                options=IPYNBExportOptions(sort_mode="top-down"),
                session_view=request.session_view,
            )
        )

        import nbformat

        notebook = nbformat.reads(ipynb_json_str, as_version=4)  # type: ignore[no-untyped-call]

        # Playwright loads temporary HTML without access to virtual file URLs.
        self._inline_virtual_files_in_notebook(notebook)

        if request.png_fallbacks:
            from marimo._export._nbformat_png_fallbacks import (
                inject_png_fallbacks_into_notebook,
            )

            inject_png_fallbacks_into_notebook(
                notebook,
                png_fallbacks=request.png_fallbacks,
            )
        emit_pdf_export_status(
            request.status_callback,
            phase="render",
            message="rendering slides PDF...",
        )
        return await self._export_slides_as_pdf(
            notebook, request.options.include_inputs, request.app.filename
        )

    def _inline_virtual_files_in_notebook(self, notebook: Any) -> None:
        """Inline virtual files in code-cell HTML outputs before PDF rendering."""
        for cell in notebook.cells:
            if cell.cell_type != "code":
                continue
            for output in cell.outputs:
                data = output.get("data", {})
                content = data.get("text/html")
                if not isinstance(content, str) or "./@file/" not in content:
                    continue
                data["text/html"], _ = replace_virtual_files_with_data_uris(
                    content,
                    file_reader=self._file_reader,
                    allowed_tags=VIRTUAL_FILE_ALLOWED_TAGS,
                    allowed_attributes=VIRTUAL_FILE_ALLOWED_ATTRIBUTES,
                    max_inline_bytes=MAX_VIRTUAL_FILE_INLINE_BYTES,
                )

    @staticmethod
    def _slide_type_for_cell(cell: Any, include_inputs: bool) -> str:
        if include_inputs:
            return "slide"
        cell_type = str(cell.get("cell_type", ""))
        if cell_type != "code":
            return "slide"
        outputs = cell.get("outputs", [])
        if isinstance(outputs, list) and outputs:
            return "slide"
        return "skip"

    @run_on_proactor_loop
    async def _export_slides_as_pdf(
        self,
        notebook: Any,
        include_inputs: bool,
        filename: str | None = None,
    ) -> bytes | None:
        """Render slides notebook to PDF using Playwright async API."""
        from nbconvert import SlidesExporter

        # Add slideshow metadata so each cell becomes a slide.
        for cell in notebook.cells:
            if "slideshow" not in cell.metadata:
                cell.metadata["slideshow"] = {}
            cell.metadata["slideshow"]["slide_type"] = (
                Exporter._slide_type_for_cell(cell, include_inputs)
            )

        # Convert to reveal.js HTML
        slides_exporter = SlidesExporter(  # type: ignore[no-untyped-call]
            config=_nbconvert_tag_remove_config(),
        )
        slides_exporter.exclude_input = not include_inputs
        html_data, _resources = slides_exporter.from_notebook_node(notebook)

        html_data = inline_pdf_assets(
            html_data, filename, file_reader=self._file_reader
        )

        async def print_slides(url: str) -> bytes:
            from playwright.async_api import (  # type: ignore[import-not-found]
                async_playwright,
            )

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    page = await browser.new_page()
                    # ?print-pdf tells reveal.js to use a linear print layout
                    await page.goto(
                        f"{url}?print-pdf",
                        wait_until="networkidle",
                    )
                    await page.evaluate(
                        """
                        () => {
                          const reveal = window.Reveal;
                          if (
                            reveal &&
                            typeof reveal.layout === "function"
                          ) {
                            reveal.layout();
                          }
                          // reveal.js hides inactive slides from assistive
                          // technology, which also drops their headings from
                          // the tagged PDF outline. Every slide is printed.
                          document
                            .querySelectorAll(".reveal .slides section[aria-hidden]")
                            .forEach((el) => el.removeAttribute("aria-hidden"));
                        }
                        """
                    )
                    await page.wait_for_timeout(300)
                    await page.add_style_tag(
                        content=(
                            ".pdf-page:last-of-type {"
                            " page-break-after: auto !important;"
                            " break-after: auto !important;"
                            "}"
                        )
                    )
                    return await print_pdf(page, prefer_css_page_size=True)
                finally:
                    await browser.close()

        pdf_data = await asyncio.to_thread(
            run_playwright_on_html, html_data, print_slides
        )

        if not isinstance(pdf_data, bytes):
            LOGGER.error("Slides PDF data is not bytes: %s", pdf_data)
            return None
        return pdf_data

    def export_assets(self, directory: Path) -> None:
        # Copy assets to the same directory as the notebook
        dirpath = Path(directory)
        LOGGER.debug(f"Copying assets to {dirpath}")
        if not dirpath.exists():
            dirpath.mkdir(parents=True, exist_ok=True)

        import shutil
        import stat

        shutil.copytree(
            ROOT,
            dirpath,
            dirs_exist_ok=True,
            copy_function=shutil.copyfile,
            ignore=(shutil.ignore_patterns("index.html")),
        )
        # copytree calls copystat() on directories, which may copy read-only permissions from the source (e.g., /nix/store).
        # Restore the write bit so marimo can create additional files.
        dirpath.chmod(dirpath.stat().st_mode | stat.S_IWUSR)
        assets_dir = dirpath / "assets"
        if assets_dir.is_dir():
            assets_dir.chmod(assets_dir.stat().st_mode | stat.S_IWUSR)

    def export_public_folder(
        self, directory: Path, marimo_file: MarimoPath
    ) -> bool:
        FOLDER_NAME = "public"
        public_dir = marimo_file.path.parent / FOLDER_NAME

        if public_dir.exists():
            import shutil

            # Copy public folder to the same directory as the notebook
            dirpath = Path(directory)
            if not dirpath.exists():
                dirpath.mkdir(parents=True, exist_ok=True)

            target_dir = dirpath / FOLDER_NAME
            if target_dir == public_dir:
                # Skip if source and target are the same
                return True

            # Copy only between real directories. If either public/ folder is
            # a symlink, files are copied from, or into, a different location.
            if public_dir.is_symlink() or target_dir.is_symlink():
                LOGGER.warning(
                    f"Skipping public folder: {public_dir} or {target_dir}"
                    " is a symlink"
                )
                return False

            LOGGER.debug(f"Copying public folder to {dirpath}")
            resolved_public = public_dir.resolve()

            # Skip entries that resolve outside public/ or whose destination
            # is a symlink.
            def ignore_links(src: str, names: list[str]) -> set[str]:
                dst = target_dir / Path(src).relative_to(public_dir)
                skipped = {
                    name
                    for name in names
                    if not (Path(src) / name)
                    .resolve()
                    .is_relative_to(resolved_public)
                    or (dst / name).is_symlink()
                }
                for name in skipped:
                    LOGGER.warning(
                        f"Skipping {Path(src) / name}: it resolves outside"
                        f" {public_dir} or its destination is a symlink"
                    )
                return skipped

            shutil.copytree(
                public_dir,
                target_dir,
                dirs_exist_ok=True,
                ignore=ignore_links,
            )
            return True

        return False


async def render_pdf(
    request: PDFExportRequest,
    *,
    file_reader: VirtualFileReader = read_virtual_file,
) -> bytes | None:
    exporter = Exporter(file_reader=file_reader)
    if request.options.preset == "slides":
        return await exporter.export_as_slides_pdf(request)
    return exporter.export_as_pdf(request)


AutoExportFormat = Literal["html", "md", "ipynb"]


class AutoExporter:
    def __init__(self) -> None:
        # Cache directories we've already created to avoid redundant checks
        self._created_dirs: set[Path] = set()
        # Thread pool for blocking I/O operations
        self._executor = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="export"
        )
        self._latest_revisions: dict[Path, int] = {}
        self._file_locks: dict[Path, asyncio.Lock] = {}

    @staticmethod
    def _export_path(
        filename: str | None, extension: AutoExportFormat
    ) -> Path:
        notebook_path = get_filename(filename)
        download_name = get_download_filename(filename, extension)
        return notebook_output_dir(notebook_path) / download_name

    def reserve_revision(
        self, filename: str | None, extension: AutoExportFormat
    ) -> int:
        filepath = self._export_path(filename, extension)
        revision = self._latest_revisions.get(filepath, 0) + 1
        self._latest_revisions[filepath] = revision
        return revision

    async def _save_file(
        self,
        filename: str | None,
        content: str,
        extension: AutoExportFormat,
        revision: int,
    ) -> bool:
        filepath = self._export_path(filename, extension)
        lock = self._file_locks.setdefault(filepath, asyncio.Lock())
        async with lock:
            if revision != self._latest_revisions.get(filepath):
                return False

            await self._ensure_export_dir_async(filepath.parent)
            loop = asyncio.get_running_loop()
            written = await loop.run_in_executor(
                self._executor, self._write_file_sync, filepath, content
            )
            return written and revision == self._latest_revisions.get(filepath)

    async def save_html(
        self, filename: str | None, html: str, *, revision: int
    ) -> bool:
        return await self._save_file(filename, html, "html", revision)

    async def save_md(
        self, filename: str | None, markdown: str, *, revision: int
    ) -> bool:
        return await self._save_file(filename, markdown, "md", revision)

    async def save_ipynb(
        self, filename: str | None, ipynb: str, *, revision: int
    ) -> bool:
        return await self._save_file(filename, ipynb, "ipynb", revision)

    def _write_file_sync(self, filepath: Path, content: str) -> bool:
        """Synchronous file write (runs in thread pool)"""
        if content == "":
            return True
        # Do not follow an export file or export directory that is a
        # symlink, so that exports stay in __marimo__.
        if filepath.is_symlink() or filepath.parent.is_symlink():
            LOGGER.warning(f"Skipping auto-export: {filepath} is a symlink")
            return False
        filepath.write_text(content, encoding="utf-8")
        return True

    async def _ensure_export_dir_async(self, export_dir: Path) -> None:
        """Async directory creation with caching to avoid redundant checks"""
        # Fast path: already created this directory
        if export_dir in self._created_dirs:
            return

        await async_path.mkdir(export_dir, parents=True, exist_ok=True)

        # Cache that we've created this directory
        self._created_dirs.add(export_dir)

    def cleanup(self) -> None:
        """Cleanup resources"""
        self._executor.shutdown(wait=False)
        self._latest_revisions.clear()
        self._file_locks.clear()


def get_html_contents() -> str:
    if GLOBAL_SETTINGS.DEVELOPMENT_MODE:
        from marimo._utils import requests

        # Fetch from a CDN
        LOGGER.info(
            "Fetching index.html from jsdelivr because in development mode"
        )
        url = f"https://cdn.jsdelivr.net/npm/@marimo-team/frontend@{__version__}/dist/index.html"
        return requests.get(url).text()

    index_html = Path(ROOT) / "index.html"
    return index_html.read_text(encoding="utf-8")
