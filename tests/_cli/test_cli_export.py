# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import inspect
import json
import shutil
import subprocess
import sys
import time
from os import path
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

import click
import pytest
from click.testing import CliRunner, Result

from marimo._cli.cli import main
from marimo._cli.export.commands import pdf
from marimo._dependencies.dependencies import DependencyManager
from marimo._export.local_modules import _ruff_import_graph
from marimo._export.local_wheels import _local_wheel_path
from marimo._output.utils import uri_decode_component
from marimo._schemas.export_options import WASMRuntimeConfig
from marimo._session.state.serialize import get_session_cache_file
from marimo._utils import async_path
from marimo._utils.paths import marimo_package_path
from marimo._utils.platform import is_windows
from marimo._utils.scripts import read_pyproject_from_script
from tests._server.templates.utils import (
    normalize_index_html,
    parse_mount_config,
)
from tests.mocks import (
    _sanitize_version,
    delete_lines_with_files,
    fake_async_playwright,
    simplify_images,
    simplify_plotly,
    snapshotter,
)

if TYPE_CHECKING:
    import pathlib

HAS_UV = DependencyManager.which("uv")
snapshot = snapshotter(__file__)

# The in-process CliRunner imports marimo from whatever location Python
# resolves (source tree locally, installed wheel in CI).  The exporter reads
# index.html from marimo_package_path() / "_static", so ensure it exists
# there.  Copy the test-fixture index.html if it's missing.
_STATIC_INDEX = (marimo_package_path() / "_static" / "index.html").resolve()
if not _STATIC_INDEX.exists():
    _STATIC_INDEX.parent.mkdir(parents=True, exist_ok=True)
    _test_index = (
        Path(__file__).resolve().parents[1]
        / "_server"
        / "templates"
        / "data"
        / "index.html"
    )
    shutil.copy(_test_index, _STATIC_INDEX)


def _is_win32() -> bool:
    return sys.platform == "win32"


def _playwright_browsers_installed() -> bool:
    """Check if Playwright Chromium browser binary is actually installed."""
    try:
        import os

        # Playwright stores browsers in PLAYWRIGHT_BROWSERS_PATH or
        # the default cache: ~/.cache/ms-playwright (Linux),
        # ~/Library/Caches/ms-playwright (macOS)
        browsers_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        if not browsers_path:
            if sys.platform == "darwin":
                browsers_path = str(
                    Path.home() / "Library" / "Caches" / "ms-playwright"
                )
            elif sys.platform == "win32":
                local = os.environ.get("LOCALAPPDATA", "")
                browsers_path = (
                    str(Path(local) / "ms-playwright") if local else ""
                )
            else:
                browsers_path = str(Path.home() / ".cache" / "ms-playwright")
        p = Path(browsers_path)
        if not p.exists():
            return False
        # Check if any chromium directory exists
        return any(d.name.startswith("chromium") for d in p.iterdir())
    except Exception:
        return False


_runner = CliRunner()


def _run_export(
    export_format: str,
    file: str,
    *extra_args: str,
    stdin: str | None = None,
) -> Result:
    """Helper to run marimo export commands via CliRunner."""
    if export_format == "html-wasm" and not HAS_UV:
        pytest.skip("uv is required for html-wasm export tests")
    return _runner.invoke(
        main,
        ["export", export_format, file, *extra_args],
        input=stdin,
    )


def _assert_success(r: Result) -> None:
    # Re-raise unexpected exceptions so failures are clearly surfaced
    if r.exception and not isinstance(r.exception, SystemExit):
        raise r.exception
    assert r.exit_code == 0, r.output


def _assert_failure(r: Result) -> None:
    assert r.exit_code != 0, r.output


def _get_snapshot_path(export_format: str, name: str) -> str:
    """Get snapshot path following the pattern export/<format>/<name>.txt"""
    return f"export/{export_format}/{name}.txt"


def _normalize_html_path(html: str, temp_file: str) -> str:
    """Normalize HTML by removing the temporary file's directory path."""
    dirname = path.dirname(temp_file)
    return html.replace(dirname, "path")


async def _wait_for_file(file: str, timeout: float = 10.0) -> None:
    """Poll until `file` exists, up to `timeout` seconds.

    Logging "Re-exporting" and finishing the write to disk are separate
    steps, so a fixed sleep between them is a race on slow CI runners.
    Poll instead of assuming the write has landed.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if await async_path.exists(file):
            return
        await asyncio.sleep(0.05)
    assert await async_path.exists(file), (
        f"{file} was not created within {timeout}s"
    )


def _write_minimal_wasm_notebook(
    file: Path,
    cell: str,
    metadata: str = "",
    app_args: str = "",
) -> None:
    file.write_text(
        f"{metadata}import marimo\n\n"
        f"app = marimo.App({app_args})\n\n"
        "@app.cell\n"
        "def __():\n"
        f"{cell}\n\n"
        'if __name__ == "__main__":\n'
        "    app.run()\n"
    )


def test_local_wheel_path_preserves_file_url_netloc(tmp_path: Path) -> None:
    notebook = tmp_path / "notebook.py"
    assert (
        _local_wheel_path("file://server/share/pkg.whl", notebook)
        == Path("//server/share/pkg.whl").resolve()
    )
    # "localhost" denotes the local machine, so it is stripped and treated
    # the same as an empty authority.
    assert _local_wheel_path(
        "file://localhost/tmp/pkg.whl", notebook
    ) == _local_wheel_path("file:///tmp/pkg.whl", notebook)


def test_ruff_import_graph_ignores_successful_stderr(tmp_path: Path) -> None:
    notebook = tmp_path / "notebook.py"
    module = tmp_path / "module.py"
    result = subprocess.CompletedProcess(
        args=(),
        returncode=0,
        stdout=json.dumps({str(notebook): [str(module)]}),
        stderr="warning",
    )
    with (
        mock.patch(
            "marimo._export.local_modules._ruff_graph_command",
            return_value=("ruff",),
        ),
        mock.patch(
            "marimo._export.local_modules.subprocess.run",
            return_value=result,
        ),
    ):
        graph = _ruff_import_graph((notebook,), (tmp_path,), notebook)

    assert graph == {notebook.resolve(): (module.resolve(),)}


def _supports_script_environments() -> bool:
    from marimo._environments.environment import ensure_supported_uv
    from marimo._environments.uv import UvError, is_uv_available

    if not is_uv_available():
        return False
    try:
        ensure_supported_uv()
    except UvError:
        return False
    return True


SUPPORTS_SCRIPT_ENVS = _supports_script_environments()


class TestExportHTML:
    @staticmethod
    def test_cli_export_html(temp_marimo_file: str) -> None:
        p = _run_export("html", temp_marimo_file)
        _assert_success(p)
        html = normalize_index_html(p.output)
        html = _normalize_html_path(html, temp_marimo_file)
        assert '<marimo-code hidden=""></marimo-code>' not in html

    @staticmethod
    def test_cli_export_html_no_code(temp_marimo_file: str) -> None:
        p = _run_export("html", temp_marimo_file, "--no-include-code")
        _assert_success(p)
        html = normalize_index_html(p.output)
        html = _normalize_html_path(html, temp_marimo_file)
        assert '<marimo-code hidden=""></marimo-code>' in html

    @staticmethod
    @pytest.mark.parametrize("single_file", [False, True])
    @pytest.mark.parametrize("mode", ["run", "edit"])
    def test_cli_export_html_wasm(
        tmp_path: Path, single_file: bool, mode: str
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(
            notebook,
            '    "hello"\n    return\n',
            app_args='layout_file="layouts/notebook.slides.json"',
        )
        layout_file = tmp_path / "layouts" / "notebook.slides.json"
        layout_file.parent.mkdir()
        layout_file.write_text('{"type": "slides", "data": {}}')
        out_dir = tmp_path / "out"
        p = _run_export(
            "html-wasm",
            str(notebook),
            "--mode",
            mode,
            "--output",
            str(out_dir),
            *(["--single-file"] if single_file else []),
        )
        _assert_success(p)
        html = Path(out_dir / "index.html").read_text()
        assert "{ filename }" not in html
        assert '<marimo-code hidden=""></marimo-code>' not in html
        assert "<marimo-wasm" in html
        assert '"showAppCode": false' in html
        if single_file:
            assert list(out_dir.iterdir()) == [out_dir / "index.html"]
            assert "cdn.jsdelivr.net/npm/@marimo-team/frontend@" in html
            assert 'src="./' not in html
            assert 'href="./' not in html
            assert "This file must be served" not in html
        else:
            assert Path(out_dir / ".nojekyll").exists()
            assert "This file must be served" in html
        mount_config = parse_mount_config((out_dir / "index.html").read_text())
        assert mount_config["mode"] == ("edit" if mode == "edit" else "read")
        assert mount_config["layout"] == {"type": "slides", "data": {}}

    @staticmethod
    @pytest.mark.parametrize(
        ("source_args", "expected_sources"),
        [
            ((), WASMRuntimeConfig()),
            (
                (
                    "--pyodide-index-url",
                    "https://mirror.example/pyodide/",
                    "--pypi-index-url",
                    "https://mirror.example/simple/",
                ),
                WASMRuntimeConfig(
                    pyodide_index_url="https://mirror.example/pyodide/",
                    pypi_index_url="https://mirror.example/simple/",
                ),
            ),
        ],
    )
    def test_cli_export_html_wasm_offline(
        tmp_path: Path,
        source_args: tuple[str, ...],
        expected_sources: WASMRuntimeConfig,
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        out_dir = tmp_path / "out"
        runtime = WASMRuntimeConfig(
            pyodide_index_url="./pyodide/",
            pyodide_lockfile_url="./lockfile/test.json",
            pypi_index_url="./packages/index/",
        )

        async def bundle(
            code: str,
            output_dir: Path,
            *,
            sources: WASMRuntimeConfig,
            local_wheel_paths: tuple[Path, ...],
        ):
            assert output_dir == out_dir
            assert sources == expected_sources
            assert local_wheel_paths == ()
            return code, runtime

        with (
            mock.patch(
                "marimo._export.offline.bundle_wasm_runtime",
                side_effect=bundle,
            ) as bundler,
            mock.patch(
                "marimo._cli.export.commands.check_offline_export_browser",
                new_callable=mock.AsyncMock,
            ) as browser_check,
            mock.patch.object(
                DependencyManager.playwright, "has", return_value=True
            ),
        ):
            result = _run_export(
                "html-wasm",
                str(notebook),
                "--output",
                str(out_dir),
                "--offline",
                *source_args,
            )
        _assert_success(result)
        browser_check.assert_awaited_once_with()
        bundler.assert_called_once()
        html = (out_dir / "index.html").read_text()
        assert 'data-pyodide-index-url="./pyodide/"' in html
        assert 'data-pyodide-lockfile-url="./lockfile/test.json"' in html
        assert 'data-pypi-index-url="./packages/index/"' in html

    @staticmethod
    @pytest.mark.parametrize(
        "source_flag", ["--pyodide-index-url", "--pypi-index-url"]
    )
    def test_cli_export_html_wasm_sources_require_offline(
        tmp_path: Path, source_flag: str
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        out_dir = tmp_path / "out"
        result = _run_export(
            "html-wasm",
            str(notebook),
            "--output",
            str(out_dir),
            "--no-sandbox",
            source_flag,
            "https://mirror.example/",
        )
        assert result.exit_code == 2
        assert "require --offline" in result.output
        assert not out_dir.exists()

    @staticmethod
    @pytest.mark.parametrize(
        ("url", "message"),
        [
            ("./pyodide/", "Expected an http(s) URL"),
            ("file:///tmp/pyodide/", "Expected an http(s) URL"),
            ("http://[::1/simple/", "Expected an http(s) URL"),
            (
                "https://user:secret-token@mirror.example/simple/",
                "Credentials in the URL are not supported",
            ),
            (
                "https://mirror.example/simple/?token=secret-token",
                "Expected a URL without a query or fragment",
            ),
        ],
    )
    def test_cli_export_html_wasm_rejects_invalid_source_urls(
        tmp_path: Path, url: str, message: str
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        out_dir = tmp_path / "out"
        result = _run_export(
            "html-wasm",
            str(notebook),
            "--output",
            str(out_dir),
            "--offline",
            "--no-sandbox",
            "--pypi-index-url",
            url,
        )
        assert result.exit_code == 2
        assert message in result.output
        assert "secret-token" not in result.output
        assert not out_dir.exists()

    @staticmethod
    @pytest.mark.parametrize(
        ("mode", "origin", "error"),
        [
            ("edit", "https://host.example:8443", None),
            ("run", "https://host.example", "requires --mode edit"),
            ("edit", "*", "Expected an HTTP(S) origin"),
        ],
    )
    def test_cli_export_html_wasm_source_export_parent_origin(
        tmp_path: Path, mode: str, origin: str, error: str | None
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        output = tmp_path / "notebook.html"
        with mock.patch(
            "marimo._cli.export.commands.resolve_notebook_local_modules",
            return_value=[],
        ):
            result = _run_export(
                "html-wasm",
                str(notebook),
                "--output",
                str(output),
                "--single-file",
                "--no-sandbox",
                "--mode",
                mode,
                "--source-export-parent-origin",
                origin,
            )
        if error is None:
            _assert_success(result)
            mount_config = parse_mount_config(
                output.read_text(encoding="utf-8")
            )
            assert mount_config["sourceExportParentOrigin"] == origin
            assert "workspaceExport" not in mount_config
        else:
            assert result.exit_code == 2
            assert error in result.output
            assert not output.exists()

    @staticmethod
    @pytest.mark.parametrize(
        ("options", "error"),
        [
            (
                (
                    "--source-export-parent-origin",
                    "https://host.example",
                    "--workspace-export-exclude",
                    "data/private",
                ),
                None,
            ),
            ((), "--workspace-export requires --source-export-parent-origin"),
            (
                (
                    "--source-export-parent-origin",
                    "https://host.example",
                    "--workspace-export-exclude",
                    "../other",
                ),
                "Expected a path relative to the notebook directory",
            ),
        ],
    )
    def test_cli_export_html_wasm_workspace_export(
        tmp_path: Path, options: tuple[str, ...], error: str | None
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        output = tmp_path / "notebook.html"
        with mock.patch(
            "marimo._cli.export.commands.resolve_notebook_local_modules",
            return_value=[],
        ):
            result = _run_export(
                "html-wasm",
                str(notebook),
                "--output",
                str(output),
                "--single-file",
                "--no-sandbox",
                "--mode",
                "edit",
                "--workspace-export",
                *options,
            )
        if error is None:
            _assert_success(result)
            config = parse_mount_config(output.read_text(encoding="utf-8"))
            assert config["workspaceExport"] == {"exclude": ["data/private"]}
        else:
            assert result.exit_code == 2
            assert error in result.output
            assert not output.exists()

    @staticmethod
    @pytest.mark.parametrize("playwright_installed", [False, True])
    def test_cli_offline_requires_browser_before_export(
        tmp_path: Path, playwright_installed: bool
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        out_dir = tmp_path / "out"
        with (
            mock.patch.object(
                DependencyManager.playwright,
                "has",
                return_value=playwright_installed,
            ),
            mock.patch(
                "marimo._cli.export.commands.check_offline_export_browser",
                new_callable=mock.AsyncMock,
                side_effect=RuntimeError("Executable doesn't exist"),
            ) as browser_check,
            mock.patch(
                "marimo._cli.export.commands.get_playwright_chromium_setup_commands",
                return_value=["python -m playwright install chromium"],
            ),
            mock.patch("marimo._export.file.export_wasm") as export,
        ):
            result = _run_export(
                "html-wasm",
                str(notebook),
                "--output",
                str(out_dir),
                "--offline",
                "--no-sandbox",
            )
        assert result.exit_code == 1
        assert "python -m playwright install chromium" in result.output
        assert not out_dir.exists()
        export.assert_not_called()
        if playwright_installed:
            browser_check.assert_awaited_once_with()
            assert "Chromium could not start" in result.output
            assert "Executable doesn't exist" in result.output
        else:
            browser_check.assert_not_awaited()
            assert "Playwright is required" in result.output

    @staticmethod
    def test_failed_wasm_export_preserves_existing_wheels(
        tmp_path: Path,
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        out_dir = tmp_path / "out"
        previous = out_dir / "public/wheels/previous-1.0-py3-none-any.whl"
        previous.parent.mkdir(parents=True)
        previous.write_bytes(b"previous wheel")
        with mock.patch(
            "marimo._export.file.export_wasm",
            side_effect=RuntimeError("export failed"),
        ):
            result = _run_export(
                "html-wasm", str(notebook), "--output", str(out_dir)
            )
        assert result.exit_code != 0
        assert previous.read_bytes() == b"previous wheel"

    @staticmethod
    def test_cli_export_html_wasm_single_file_dev_version(
        tmp_path: Path,
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        output = tmp_path / "notebook.html"
        with mock.patch("marimo._templates.__version__", "0.24.2.dev123"):
            result = _run_export(
                "html-wasm",
                str(notebook),
                "--single-file",
                "--no-sandbox",
                "-o",
                str(output),
            )
        _assert_success(result)
        html = output.read_text()
        assert (
            "https://cdn.jsdelivr.net/npm/@marimo-team/frontend@0.24.2-dev123/dist/"
            in html
        )
        assert "frontend@0.24.2.dev123" not in html

    @staticmethod
    @pytest.mark.parametrize(
        "resource", ["module", "wheel", "cloudflare", "offline"]
    )
    def test_cli_export_html_wasm_single_file_requires_directory(
        tmp_path: Path, resource: str
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(
            notebook, "    import helper\n    return\n"
        )
        if resource == "module":
            (tmp_path / "helper.py").write_text("value = 1\n")
        elif resource == "wheel":
            wheel = tmp_path / "helper-1.0.0-py3-none-any.whl"
            wheel.touch()
            notebook.write_text(
                '# /// script\n# dependencies = ["helper @ ./helper-1.0.0-py3-none-any.whl"]\n# ///\n'
                + notebook.read_text()
            )
        output = tmp_path / "out" / "notebook.html"
        result = _run_export(
            "html-wasm",
            str(notebook),
            "--single-file",
            "--no-sandbox",
            "-o",
            str(output),
            *(["--include-cloudflare"] if resource == "cloudflare" else []),
            *(["--offline"] if resource == "offline" else []),
        )
        assert result.exit_code == 2
        assert "--single-file" in result.output
        assert not output.parent.exists()

    @staticmethod
    def test_cli_export_html_wasm_single_file_execute(tmp_path: Path) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(notebook, '    "hello"\n    return\n')
        output = tmp_path / "out" / "notebook.html"
        result = _run_export(
            "html-wasm",
            str(notebook),
            "--single-file",
            "--execute",
            "--no-sandbox",
            "-o",
            str(output),
        )
        _assert_success(result)
        assert list(output.parent.iterdir()) == [output]
        assert parse_mount_config(output.read_text())["session"] is not None

    @staticmethod
    def test_cli_export_html_wasm_packages_local_modules(
        tmp_path: Path,
    ) -> None:
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(
            notebook,
            "    import foo\n"
            "    from baz import hmm, other\n"
            "    return foo, hmm, other\n",
            """
# /// script
# dependencies = ["foo>=1"]
# ///
""".lstrip(),
        )
        (tmp_path / "foo.py").write_text("from helpers import value\n")
        (tmp_path / "helpers.py").write_text("value = 'helper'\n")
        baz = tmp_path / "baz"
        baz.mkdir()
        (baz / "hmm.py").write_text("value = 'hmm'\n")
        (baz / "other.py").write_text("value = 'other'\n")

        out_dir = tmp_path / "out"
        stale_wheel_dir = out_dir / "public" / "wheels"
        stale_wheel_dir.mkdir(parents=True)
        (
            stale_wheel_dir / "stale-0.0.0+marimo.old-py3-none-any.whl"
        ).write_bytes(b"stale")
        (stale_wheel_dir / "old_explicit-0.1.0-py3-none-any.whl").write_bytes(
            b"stale"
        )
        p = _run_export(
            "html-wasm",
            str(notebook),
            "--output",
            str(out_dir),
        )
        _assert_success(p)

        html = (out_dir / "index.html").read_text()
        code = html.split('<marimo-code hidden="">', 1)[1].split(
            "</marimo-code>", 1
        )[0]
        decoded_code = uri_decode_component(code)
        dependencies = (read_pyproject_from_script(decoded_code) or {}).get(
            "dependencies", []
        )
        assert any(
            dependency.startswith("foo @ ../public/wheels/foo-")
            for dependency in dependencies
        )
        assert not any(dependency == "foo>=1" for dependency in dependencies)
        assert any(
            dependency.startswith("helpers @ ../public/wheels/helpers-")
            for dependency in dependencies
        )
        assert any(
            dependency.startswith("baz @ ../public/wheels/baz-")
            for dependency in dependencies
        )
        wheel_dir = out_dir / "public" / "wheels"
        assert not (
            wheel_dir / "stale-0.0.0+marimo.old-py3-none-any.whl"
        ).exists()
        assert not (wheel_dir / "old_explicit-0.1.0-py3-none-any.whl").exists()

    @staticmethod
    def test_cli_export_html_wasm_copies_pep723_local_wheels(
        tmp_path: Path,
    ) -> None:
        dist = tmp_path / "dist"
        dist.mkdir()
        uv_wheel = dist / "demo_local-0.1.0-py3-none-any.whl"
        direct_wheel = dist / "direct_wheel-0.2.0-py3-none-any.whl"
        uv_wheel.write_bytes(b"wheel")
        direct_wheel.write_bytes(b"wheel")
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(
            notebook,
            '    value = "plain"\n    return value,\n',
            f"""
# /// script
# dependencies = [
#     "demo-local[extra]",
#     "direct-wheel @ {direct_wheel.as_uri()} ; python_version >= '3.11'   ",
# ]
# [tool.uv.sources]
# demo-local = {{ path = "dist/demo_local-0.1.0-py3-none-any.whl" }}
# ///
""".lstrip(),
        )

        out_dir = tmp_path / "out"
        p = _run_export(
            "html-wasm",
            str(notebook),
            "--output",
            str(out_dir),
        )
        _assert_success(p)

        wheel_dir = out_dir / "public" / "wheels"
        assert (wheel_dir / uv_wheel.name).read_bytes() == b"wheel"
        assert (wheel_dir / direct_wheel.name).read_bytes() == b"wheel"
        html = (out_dir / "index.html").read_text()
        code = html.split('<marimo-code hidden="">', 1)[1].split(
            "</marimo-code>", 1
        )[0]
        dependencies = (
            read_pyproject_from_script(uri_decode_component(code)) or {}
        ).get("dependencies", [])
        assert (
            f"demo-local[extra] @ ../public/wheels/{uv_wheel.name}"
            in dependencies
        )
        assert (
            f"direct-wheel @ ../public/wheels/{direct_wheel.name}"
            " ; python_version >= '3.11'"
        ) in dependencies

    @staticmethod
    def test_cli_export_html_wasm_no_override(temp_marimo_file: str) -> None:
        out_dir = Path(temp_marimo_file).parent / "out"
        out_dir.mkdir()
        Path(out_dir / "index.html").touch()
        with mock.patch(
            "marimo._cli.export.commands.prompt_to_overwrite",
            return_value=False,
        ):
            p = _run_export(
                "html-wasm",
                temp_marimo_file,
                "--mode",
                "edit",
                "--output",
                str(out_dir),
            )
            _assert_success(p)
            html = Path(out_dir / "index.html").read_text()
            assert "" == html

    @staticmethod
    def test_cli_export_html_wasm_override(temp_marimo_file: str) -> None:
        out_dir = Path(temp_marimo_file).parent / "out"
        out_dir.mkdir()
        Path(out_dir / "index.html").touch()
        with mock.patch(
            "marimo._cli.export.commands.prompt_to_overwrite",
            return_value=True,
        ):
            p = _run_export(
                "html-wasm",
                temp_marimo_file,
                "--mode",
                "edit",
                "--output",
                str(out_dir),
            )
            _assert_success(p)
            html = Path(out_dir / "index.html").read_text()
            assert "" != html

    @staticmethod
    def test_cli_export_html_wasm_public_folder(temp_marimo_file: str) -> None:
        # Create public folder next to temp file with some content
        public_dir = Path(temp_marimo_file).parent / "public"
        public_dir.mkdir(exist_ok=True)
        (public_dir / "test.txt").write_text("test content")

        out_dir = Path(temp_marimo_file).parent / "out"
        p = _run_export(
            "html-wasm", temp_marimo_file, "--output", str(out_dir)
        )
        _assert_success(p)
        # Verify public folder was copied
        assert (out_dir / "public" / "test.txt").exists()
        assert (out_dir / "public" / "test.txt").read_text() == "test content"

        # Try exporting to the same directory that contains the public folder
        p = _run_export(
            "html-wasm", temp_marimo_file, "--output", str(public_dir.parent)
        )
        _assert_success(p)

        # Clean up
        shutil.rmtree(public_dir)

    @staticmethod
    def test_cli_export_html_wasm_public_folder_skips_external_symlinks(
        temp_marimo_file: str,
    ) -> None:
        notebook_dir = Path(temp_marimo_file).parent
        (notebook_dir / "other.txt").write_text("other")
        (notebook_dir / "assets").mkdir()
        (notebook_dir / "assets" / "logo.txt").write_text("logo")
        public_dir = notebook_dir / "public"
        public_dir.mkdir()
        (public_dir / "data.txt").write_text("public")
        (public_dir / "notes.txt").write_text("updated")
        existing = notebook_dir / "existing.txt"
        existing.write_text("original")
        out_dir = notebook_dir / "out"
        (out_dir / "public").mkdir(parents=True)
        try:
            (public_dir / "other.txt").symlink_to("../other.txt")
            (public_dir / "assets").symlink_to(notebook_dir / "assets")
            (public_dir / "data-link.txt").symlink_to("data.txt")
            (out_dir / "public" / "notes.txt").symlink_to(existing)
        except OSError:
            pytest.skip("symlinks are not available")

        p = _run_export(
            "html-wasm", temp_marimo_file, "--output", str(out_dir)
        )
        _assert_success(p)
        assert (out_dir / "public" / "data.txt").read_text() == "public"
        assert (out_dir / "public" / "data-link.txt").read_text() == "public"
        assert not (out_dir / "public" / "other.txt").exists()
        assert not (out_dir / "public" / "assets").exists()
        assert existing.read_text() == "original"

    @staticmethod
    def test_cli_export_html_wasm_skips_symlinked_public_folders(
        temp_marimo_file: str,
    ) -> None:
        notebook_dir = Path(temp_marimo_file).parent
        other_dir = notebook_dir / "other"
        other_dir.mkdir()
        linked_out = notebook_dir / "linked-out"
        linked_out.mkdir()
        try:
            (notebook_dir / "public").symlink_to(".")
            (linked_out / "public").symlink_to(other_dir)
        except OSError:
            pytest.skip("symlinks are not available")

        out_dir = notebook_dir / "out"
        p = _run_export(
            "html-wasm", temp_marimo_file, "--output", str(out_dir)
        )
        _assert_success(p)
        assert not (out_dir / "public").exists()

        (notebook_dir / "public").unlink()
        (notebook_dir / "public").mkdir()
        (notebook_dir / "public" / "data.txt").write_text("data")
        p = _run_export(
            "html-wasm", temp_marimo_file, "--output", str(linked_out)
        )
        _assert_success(p)
        assert list(other_dir.iterdir()) == []

    @staticmethod
    def test_cli_export_html_wasm_skips_symlinked_non_wheel(
        tmp_path: Path,
    ) -> None:
        readme = tmp_path / "README.txt"
        readme.write_bytes(b"not a wheel")
        try:
            (tmp_path / "helper-1.0.0-py3-none-any.whl").symlink_to(readme)
        except OSError:
            pytest.skip("symlinks are not available")
        notebook = tmp_path / "notebook.py"
        _write_minimal_wasm_notebook(
            notebook,
            "    return\n",
            '# /// script\n# dependencies = ["helper @ ./helper-1.0.0-py3-none-any.whl"]\n# ///\n',
        )

        out_dir = tmp_path / "out"
        p = _run_export("html-wasm", str(notebook), "--output", str(out_dir))
        _assert_success(p)
        assert not any(
            path.read_bytes() == b"not a wheel"
            for path in out_dir.rglob("*")
            if path.is_file()
        )

    @staticmethod
    def test_cli_export_html_wasm_cloudflare(temp_marimo_file: str) -> None:
        out_dir = Path(temp_marimo_file).parent / "cloudflare" / "out"
        p = _run_export(
            "html-wasm",
            temp_marimo_file,
            "--output",
            str(out_dir),
            "--include-cloudflare",
        )
        _assert_success(p)

        # Verify Cloudflare files were created
        assert (out_dir.parent / "index.js").exists()
        assert (out_dir.parent / "wrangler.jsonc").exists()

        # Verify index.js content
        index_js = (out_dir.parent / "index.js").read_text()
        assert "env.ASSETS.fetch(request)" in index_js

        # Verify wrangler.jsonc content
        wrangler = (out_dir.parent / "wrangler.jsonc").read_text()
        assert "name" in wrangler
        assert "main" in wrangler

    @staticmethod
    def test_cli_export_html_wasm_output_is_file(
        temp_marimo_file: str,
    ) -> None:
        out_dir = Path(temp_marimo_file).parent / "out_file"
        output_path = str(out_dir / "foo.html")
        p = _run_export("html-wasm", temp_marimo_file, "--output", output_path)
        _assert_success(p)
        assert Path(out_dir / "foo.html").exists()
        assert not Path(out_dir / "index.html").exists()
        html = Path(out_dir / "foo.html").read_text()
        assert "<marimo-wasm" in html

    @staticmethod
    def test_cli_export_html_wasm_read(temp_marimo_file: str) -> None:
        out_dir = Path(temp_marimo_file).parent / "out"
        p = _run_export(
            "html-wasm",
            temp_marimo_file,
            "--mode",
            "run",
            "--output",
            str(out_dir),
        )
        _assert_success(p)
        html = Path(out_dir / "index.html").read_text()
        assert '"mode": "read"' in html
        assert '<marimo-code hidden=""></marimo-code>' not in html
        assert '"showAppCode": false' in html
        assert "<marimo-wasm" in html

    @pytest.mark.skipif(
        # if hangs on watchdog, add a dependency check
        condition=_is_win32() or not HAS_UV,
        reason="requires uv and is flaky on Windows",
    )
    @staticmethod
    def test_cli_export_html_wasm_watch(temp_marimo_file: str) -> None:
        out_dir = Path(temp_marimo_file).parent / "out"
        p = subprocess.Popen(
            [
                "marimo",
                "export",
                "html-wasm",
                temp_marimo_file,
                "--output",
                out_dir,
                "--watch",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        watch_echo_found = False
        for _ in range(10):  # read 10 lines
            line = p.stdout.readline()
            if not line:
                break
            line_str = line.decode()
            if f"Watching {temp_marimo_file}" in line_str:
                watch_echo_found = True
                break
            time.sleep(0.01)  # avoid flaky test
        assert watch_echo_found is True

        # Modify file
        with open(temp_marimo_file, "a") as f:
            f.write("\n# comment\n")

        assert p.poll() is None
        for _ in range(5):
            line = p.stdout.readline().decode()
            if line:
                assert "Re-exporting" in line
                break
            time.sleep(0.01)

    @staticmethod
    def test_cli_export_async(temp_async_marimo_file: str) -> None:
        p = _run_export("html", temp_async_marimo_file)
        _assert_success(p)
        stderr = p.stderr or ""
        assert "ValueError" not in stderr
        assert "Traceback" not in stderr
        html = normalize_index_html(p.output)
        html = _normalize_html_path(html, temp_async_marimo_file)
        assert '<marimo-code hidden=""></marimo-code>' not in html

    @staticmethod
    def test_export_html_with_errors(
        temp_marimo_file_with_errors: str,
    ) -> None:
        p = _run_export("html", temp_marimo_file_with_errors)
        _assert_failure(p)
        html = normalize_index_html(p.output)
        # Errors but still produces HTML
        assert " division by zero" in p.stderr
        assert "<marimo-code" in html

    @staticmethod
    def test_export_html_with_multiple_definitions(
        temp_marimo_file_with_multiple_definitions: str,
    ) -> None:
        p = _run_export("html", temp_marimo_file_with_multiple_definitions)
        _assert_failure(p)
        # Errors but still produces HTML
        assert "MultipleDefinitionError" in p.stderr
        assert "<marimo-code" in p.output

    @pytest.mark.skipif(
        condition=DependencyManager.watchdog.has(),
        reason="hangs when watchdog is installed",
    )
    async def test_export_watch(self, temp_marimo_file: str) -> None:
        temp_out_file = temp_marimo_file.replace(".py", ".html")
        p = subprocess.Popen(  # noqa: ASYNC220
            [
                "marimo",
                "export",
                "html",
                temp_marimo_file,
                "--watch",
                "--output",
                temp_out_file,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Wait for the message
        while True:
            line = p.stdout.readline().decode()
            if line:
                assert f"Watching {temp_marimo_file}" in line
                break

        assert not await async_path.exists(temp_out_file)

        # Modify file
        with open(temp_marimo_file, "a") as f:  # noqa: ASYNC230
            f.write("\n# comment\n")

        assert p.poll() is None
        # Wait for rebuild
        # TODO: This hangs when watchdog is installed.
        while True:
            line = p.stdout.readline().decode()
            if line:
                assert "Re-exporting" in line
                break

    @pytest.mark.skipif(
        condition=DependencyManager.watchdog.has(),
        reason="hangs when watchdog is installed",
    )
    def test_export_watch_no_out_dir(self, temp_marimo_file: str) -> None:
        p = subprocess.Popen(
            [
                "marimo",
                "export",
                "html",
                temp_marimo_file,
                "--watch",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Should return an error
        while True:
            line = p.stderr.readline().decode()
            if line:
                assert (
                    "cannot use --watch without providing an output file "
                    "with --output" in line
                )
                break

    @staticmethod
    @pytest.mark.skipif(not HAS_UV, reason="uv is required for sandbox tests")
    @pytest.mark.skipif(
        not SUPPORTS_SCRIPT_ENVS, reason="uv >= 0.7.21 required"
    )
    def test_cli_export_html_sandbox(temp_marimo_file: str) -> None:
        # Must use subprocess: sandbox re-invokes via uv using sys.argv[1:]
        p = subprocess.run(
            ["marimo", "export", "html", temp_marimo_file, "--sandbox"],
            check=False,
            capture_output=True,
        )
        assert p.returncode == 0, p.stderr.decode()
        output = p.stderr.decode()
        # Check for sandbox message
        assert "Running in a sandbox" in output
        assert "Using script environment" in output
        html = normalize_index_html(output)
        html = _normalize_html_path(html, temp_marimo_file)
        assert '<marimo-code hidden=""></marimo-code>' not in html

    @staticmethod
    def test_cli_export_html_sandbox_no_prompt(temp_marimo_file: str) -> None:
        p = _run_export("html", temp_marimo_file, "--no-sandbox")
        _assert_success(p)

    @staticmethod
    def test_cli_export_html_force_overwrite(temp_marimo_file: str) -> None:
        """
        Test that the --force/-f flag allows overwriting an existing file
        using a simple, error-free notebook.
        """
        output_path = Path(temp_marimo_file).parent / "output.html"

        # First export creates the file
        p1 = _run_export("html", temp_marimo_file, "-o", str(output_path))
        _assert_success(p1)

        # With TTY simulated, "n\n" on stdin causes graceful exit (no overwrite)
        with mock.patch("marimo._cli.utils.stdout") as mock_stdout:
            mock_stdout.isatty.return_value = True
            p2 = _run_export(
                "html", temp_marimo_file, "-o", str(output_path), stdin="n\n"
            )
        assert p2.exit_code == 0, "Expected graceful exit when user answers no"

        # --force skips the prompt entirely
        p3 = _run_export(
            "html", temp_marimo_file, "-o", str(output_path), "--force"
        )
        _assert_success(p3)


class TestExportHtmlSmokeTests:
    def _assert_no_traceback(self, p: Result) -> None:
        """Assert no traceback in stdout or stderr."""
        assert not any(
            line.startswith("Traceback") for line in p.stderr.splitlines()
        )
        assert not any(
            line.startswith("Traceback") for line in p.output.splitlines()
        )

    def _assert_not_errored(self, p: Result) -> None:
        _assert_success(p)
        self._assert_no_traceback(p)

    def _assert_has_errors(self, p: Result) -> None:
        _assert_failure(p)
        assert any(
            "Export was successful, but some cells failed to execute" in line
            for line in p.stderr.splitlines()
        ), p.output
        self._assert_no_traceback(p)

    def _export_tutorial(
        self,
        tmp_path: pathlib.Path,
        module_import: str,
        filename: str = "mod.py",
        extra_args: tuple[str, ...] = (),
    ) -> Result:
        """Helper to export a tutorial module to HTML."""
        module = __import__(
            f"marimo._tutorials.{module_import}",
            fromlist=[module_import],
        )
        file = tmp_path / filename
        out = tmp_path / "out.html"
        file.write_text(inspect.getsource(module), encoding="utf-8")
        p = _run_export("html", str(file), "-o", str(out), *extra_args)
        assert Path(out).exists()
        return p

    def test_export_intro_tutorial(self, tmp_path: pathlib.Path) -> None:
        p = self._export_tutorial(tmp_path, "intro", "intro.py")
        self._assert_not_errored(p)

    def test_export_ui_tutorial(self, tmp_path: pathlib.Path) -> None:
        p = self._export_tutorial(tmp_path, "ui")
        self._assert_not_errored(p)

    def test_export_dataflow_tutorial(self, tmp_path: pathlib.Path) -> None:
        p = self._export_tutorial(
            tmp_path, "dataflow", extra_args=("--no-sandbox",)
        )
        self._assert_has_errors(p)

    def test_export_layout_tutorial(self, tmp_path: pathlib.Path) -> None:
        p = self._export_tutorial(tmp_path, "layout")
        self._assert_not_errored(p)

    @pytest.mark.skipif(
        condition=not DependencyManager.matplotlib.has(),
        reason="matplotlib is not installed",
    )
    def test_export_plots_tutorial(self, tmp_path: pathlib.Path) -> None:
        p = self._export_tutorial(
            tmp_path, "plots", "plots.py", extra_args=("--no-sandbox",)
        )
        self._assert_not_errored(p)

    def test_export_marimo_for_jupyter_users(
        self, tmp_path: pathlib.Path
    ) -> None:
        p = self._export_tutorial(tmp_path, "for_jupyter_users")
        self._assert_has_errors(p)


class TestExportScript:
    @staticmethod
    def test_export_script(temp_marimo_file: str) -> None:
        p = _run_export("script", temp_marimo_file)
        _assert_success(p)
        snapshot(_get_snapshot_path("script", "script"), p.output)

    @staticmethod
    def test_export_script_async(temp_async_marimo_file: str) -> None:
        p = _run_export("script", temp_async_marimo_file)
        assert p.exit_code == 1, p.output
        assert "Cannot export a notebook with async code to a flat script" in (
            p.output
        )

    @staticmethod
    def test_export_script_with_multiple_definitions(
        temp_marimo_file_with_multiple_definitions: str,
    ) -> None:
        p = _run_export("script", temp_marimo_file_with_multiple_definitions)
        _assert_failure(p)
        # MultipleDefinitionError is uncaught; CliRunner stores it in exception
        error_message = str(p.exception) if p.exception else p.output
        assert "multiple definitions of the name x" in error_message

    @staticmethod
    def test_export_script_with_errors(
        temp_marimo_file_with_errors: str,
    ) -> None:
        p = _run_export("script", temp_marimo_file_with_errors)
        _assert_success(p)
        snapshot(
            _get_snapshot_path("script", "script_with_errors"),
            p.output,
        )

    @staticmethod
    def test_export_script_with_inline_deps(
        temp_sandboxed_marimo_file: str,
    ) -> None:
        p = _run_export("script", temp_sandboxed_marimo_file)
        _assert_success(p)
        output = p.stdout
        assert "# /// script" in output
        assert "polars" in output
        snapshot(_get_snapshot_path("script", "script_sandboxed"), output)

    @pytest.mark.skipif(
        condition=DependencyManager.watchdog.has() or _is_win32(),
        reason="hangs when watchdog is installed, flaky on Windows",
    )
    async def test_export_watch_script(self, temp_marimo_file: str) -> None:
        temp_out_file = temp_marimo_file.replace(".py", ".script.py")
        p = subprocess.Popen(  # noqa: ASYNC220
            [
                "marimo",
                "export",
                "script",
                temp_marimo_file,
                "--watch",
                "--output",
                temp_out_file,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Wait for the message
        while True:
            line = p.stdout.readline().decode()
            if line:
                assert f"Watching {temp_marimo_file}" in line
                break

        assert not await async_path.exists(temp_out_file)

        # Modify file
        with open(temp_marimo_file, "a") as f:  # noqa: ASYNC230
            f.write("\n# comment\n")

        assert p.poll() is None
        # Wait for rebuild
        while True:
            line = p.stdout.readline().decode()
            if line:
                assert "Re-exporting" in line
                break

        await _wait_for_file(temp_out_file)

    @pytest.mark.skipif(
        condition=DependencyManager.watchdog.has(),
        reason="hangs when watchdog is installed",
    )
    def test_export_watch_script_no_out_dir(
        self, temp_marimo_file: str
    ) -> None:
        p = subprocess.Popen(
            [
                "marimo",
                "export",
                "script",
                temp_marimo_file,
                "--watch",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Should return an error
        while True:
            line = p.stderr.readline().decode()
            if line:
                assert (
                    "cannot use --watch without providing an output file "
                    "with --output" in line
                )
                break


class TestExportMarkdown:
    @staticmethod
    def test_export_markdown(temp_marimo_file: str) -> None:
        p = _run_export("md", temp_marimo_file)
        _assert_success(p)
        snapshot(_get_snapshot_path("md", "markdown"), p.output)

    @staticmethod
    def test_export_markdown_async(temp_async_marimo_file: str) -> None:
        p = _run_export("md", temp_async_marimo_file)
        _assert_success(p)
        snapshot(_get_snapshot_path("md", "async"), p.output)

    @staticmethod
    def test_export_markdown_broken(temp_unparsable_marimo_file: str) -> None:
        p = _run_export("md", temp_unparsable_marimo_file)
        _assert_success(p)
        snapshot(_get_snapshot_path("md", "broken"), p.output)

    @staticmethod
    def test_export_markdown_with_flavor(temp_marimo_file: str) -> None:
        p = _run_export("md", temp_marimo_file, "--flavor", "qmd")
        _assert_success(p)
        assert "```{marimo .python" in p.output

    @staticmethod
    def test_export_markdown_with_mdx_flavor(
        temp_marimo_file: str,
    ) -> None:
        p = _run_export("md", temp_marimo_file, "--flavor", "mdx")
        _assert_success(p)
        assert "```python marimo" in p.output

    @staticmethod
    def test_export_markdown_infers_qmd_from_output(
        temp_marimo_file: str, tmp_path: Path
    ) -> None:
        output = tmp_path / "output-target.qmd"

        p = _run_export("md", temp_marimo_file, "--output", str(output))

        _assert_success(p)
        contents = output.read_text()
        assert "title: Notebook" in contents
        assert "title: Output Target" not in contents
        assert "```{marimo .python" in contents

    @staticmethod
    def test_export_markdown_infers_mystmd_from_output(
        temp_marimo_file: str, tmp_path: Path
    ) -> None:
        output = tmp_path / "notebook.myst.md"

        p = _run_export("md", temp_marimo_file, "--output", str(output))

        _assert_success(p)
        assert "```{marimo} python" in output.read_text()

    @staticmethod
    def test_export_markdown_infers_mdx_from_output(
        temp_marimo_file: str, tmp_path: Path
    ) -> None:
        output = tmp_path / "notebook.mdx"

        p = _run_export("md", temp_marimo_file, "--output", str(output))

        _assert_success(p)
        assert "```python marimo" in output.read_text()

    @staticmethod
    def test_export_markdown_stdout_uses_default_flavor(
        temp_marimo_file: str,
    ) -> None:
        p = _run_export("md", temp_marimo_file)

        _assert_success(p)
        assert "```{marimo .python" not in p.output
        assert "```{marimo} python" not in p.output
        assert "```python {.marimo" in p.output

    @staticmethod
    def test_export_markdown_help_documents_stdout_inference() -> None:
        p = _runner.invoke(main, ["export", "md", "--help"])

        _assert_success(p)
        assert "shell redirection is not inspected" in " ".join(
            p.output.split()
        )

    @staticmethod
    def test_export_markdown_explicit_flavor_overrides_output(
        temp_marimo_file: str, tmp_path: Path
    ) -> None:
        output = tmp_path / "notebook.qmd"

        p = _run_export(
            "md",
            temp_marimo_file,
            "--output",
            str(output),
            "--flavor",
            "pymdown",
        )

        _assert_success(p)
        assert "```{marimo .python" not in output.read_text()

    @staticmethod
    def test_export_markdown_with_errors(
        temp_marimo_file_with_errors: str,
    ) -> None:
        p = _run_export("md", temp_marimo_file_with_errors)
        _assert_success(p)
        snapshot(
            _get_snapshot_path("md", "export_markdown_with_errors"),
            p.output,
        )

    @pytest.mark.skipif(
        condition=DependencyManager.watchdog.has() or _is_win32(),
        reason="hangs when watchdog is installed, flaky on Windows",
    )
    async def test_export_watch_markdown(self, temp_marimo_file: str) -> None:
        temp_out_file = temp_marimo_file.replace(".py", ".md")
        p = subprocess.Popen(  # noqa: ASYNC220
            [
                "marimo",
                "export",
                "md",
                temp_marimo_file,
                "--watch",
                "--output",
                temp_out_file,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Wait for the message
        while True:
            line = p.stdout.readline().decode()
            if line:
                assert f"Watching {temp_marimo_file}" in line
                break

        assert not await async_path.exists(temp_out_file)

        # Modify file
        with open(temp_marimo_file, "a") as f:  # noqa: ASYNC230
            f.write("\n# comment\n")

        assert p.poll() is None
        # Wait for rebuild
        while True:
            line = p.stdout.readline().decode()
            if line:
                assert "Re-exporting" in line
                break

        await _wait_for_file(temp_out_file)

    @pytest.mark.skipif(
        condition=DependencyManager.watchdog.has(),
        reason="hangs when watchdog is installed",
    )
    def test_export_watch_markdown_no_out_dir(
        self, temp_marimo_file: str
    ) -> None:
        p = subprocess.Popen(
            [
                "marimo",
                "export",
                "md",
                temp_marimo_file,
                "--watch",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Should return an error
        while True:
            line = p.stderr.readline().decode()
            if line:
                assert (
                    "cannot use --watch without providing an output file "
                    "with --output" in line
                )
                break


class TestExportIpynb:
    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb(self, temp_marimo_file_with_md: str) -> None:
        p = _run_export("ipynb", temp_marimo_file_with_md)
        _assert_success(p)
        # ipynb has non-deterministic ids
        snapshot(_get_snapshot_path("ipynb", "ipynb"), p.output)

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb_sort_modes(
        self, temp_marimo_file_with_md: str
    ) -> None:
        # Test topological sort (default)
        p = _run_export("ipynb", temp_marimo_file_with_md)
        _assert_success(p)
        topo_output = p.output

        # Test top-down sort
        p = _run_export(
            "ipynb", temp_marimo_file_with_md, "--sort", "top-down"
        )
        _assert_success(p)
        topdown_output = p.output
        snapshot(_get_snapshot_path("ipynb", "ipynb_topdown"), topdown_output)

        # Outputs should be different since sorting is different
        assert topo_output != topdown_output

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb_with_outputs(
        self, temp_marimo_file_with_md: str
    ) -> None:
        # Test without outputs (default)
        p = _run_export("ipynb", temp_marimo_file_with_md)
        _assert_success(p)
        no_outputs = p.output

        # Test with outputs
        p = _run_export("ipynb", temp_marimo_file_with_md, "--include-outputs")
        _assert_success(p)
        with_outputs = p.output
        snapshot(
            _get_snapshot_path("ipynb", "ipynb_with_outputs"), with_outputs
        )

        # Outputs should be different since one includes execution results
        assert no_outputs != with_outputs

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb_with_media_outputs(
        self, temp_marimo_file_with_media: str
    ) -> None:
        # Test with outputs
        p = _run_export(
            "ipynb",
            temp_marimo_file_with_media,
            "--include-outputs",
            "--no-sandbox",
        )
        _assert_success(p)
        with_outputs = p.output
        with_outputs = simplify_images(with_outputs)
        with_outputs = simplify_plotly(with_outputs)
        with_outputs = _sanitize_version(with_outputs)
        snapshot(
            _get_snapshot_path("ipynb", "ipynb_with_media_outputs"),
            with_outputs.strip(),
        )

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb_with_multiple_definitions(
        self, temp_marimo_file_with_multiple_definitions: str
    ) -> None:
        p = _run_export(
            "ipynb",
            temp_marimo_file_with_multiple_definitions,
            "--include-outputs",
        )
        _assert_failure(p)
        # Error is now captured in the ipynb output as a proper Jupyter error
        output = p.output
        assert "multiple-defs" in output
        assert "was defined by another cell" in output

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has() or is_windows(),
        reason="This test requires nbformat. Or windows.",
    )
    def test_export_ipynb_with_errors(
        self, temp_marimo_file_with_errors: str
    ) -> None:
        p = _run_export(
            "ipynb", temp_marimo_file_with_errors, "--include-outputs"
        )
        _assert_failure(p)
        # Error is now captured in the ipynb output (stdout) as a proper
        # Jupyter error output, not printed to stderr
        output = p.output
        assert "division by zero" in output
        output = delete_lines_with_files(output)
        snapshot(_get_snapshot_path("ipynb", "ipynb_with_errors"), output)

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb_with_cli_args(
        self, temp_marimo_file_with_md: str
    ) -> None:
        p = _run_export(
            "ipynb",
            temp_marimo_file_with_md,
            "--include-outputs",
            "--",
            "--arg1",
            "foo",
            "--arg2",
            "bar",
        )
        _assert_success(p)

    @pytest.mark.skipif(
        not DependencyManager.nbformat.has(),
        reason="This test requires nbformat.",
    )
    def test_export_ipynb_cli_args_passed_to_export(
        self, temp_marimo_file_with_md: str
    ) -> None:
        from marimo._export.requests import ExportResult

        fake_result = ExportResult(
            contents="{}", download_filename="test.ipynb", did_error=False
        )

        async def fake_export(*args: Any, **kwargs: Any) -> ExportResult:
            del args, kwargs
            return fake_result

        with mock.patch(
            "marimo._export.file.export_ipynb",
            side_effect=fake_export,
        ) as mock_export:
            p = _run_export(
                "ipynb",
                temp_marimo_file_with_md,
                "--include-outputs",
                "--",
                "--arg1",
                "foo",
                "--arg2",
                "bar",
            )
            _assert_success(p)

            mock_export.assert_called_once()
            request = mock_export.call_args.args[0]
            assert request.execution is not None
            assert request.execution.cli_args == {
                "arg1": "foo",
                "arg2": "bar",
            }
            assert request.execution.argv == [
                "--arg1",
                "foo",
                "--arg2",
                "bar",
            ]

    @staticmethod
    @pytest.mark.skipif(
        not HAS_UV or not DependencyManager.nbformat.has(),
        reason="This test requires both uv and nbformat.",
    )
    @pytest.mark.skipif(
        not SUPPORTS_SCRIPT_ENVS, reason="uv >= 0.7.21 required"
    )
    def test_cli_export_ipynb_sandbox(temp_marimo_file: str) -> None:
        output_file = temp_marimo_file.replace(".py", "_sandbox.ipynb")
        # Must use subprocess: sandbox re-invokes via uv using sys.argv[1:]
        p = subprocess.run(
            [
                "marimo",
                "export",
                "ipynb",
                temp_marimo_file,
                "--sandbox",
                "--include-outputs",
                "--output",
                output_file,
            ],
            check=False,
            capture_output=True,
        )
        assert p.returncode == 0, p.stderr.decode()
        output = p.stderr.decode()
        # Check for sandbox message
        assert "Running in a sandbox" in output
        assert "Using script environment" in output

    @staticmethod
    @pytest.mark.skipif(
        not HAS_UV or not DependencyManager.nbformat.has(),
        reason="This test requires both uv and nbformat.",
    )
    def test_cli_export_ipynb_sandbox_no_outputs(
        temp_marimo_file: str,
    ) -> None:
        # Should not use sandbox when not including outputs
        p = _run_export(
            "ipynb",
            temp_marimo_file,
            "--sandbox",
            "--no-include-outputs",
        )
        _assert_success(p)
        output = p.output
        # Should be valid JSON since sandbox is not used
        notebook = json.loads(output)
        assert "cells" in notebook
        assert "nbformat" in notebook

    @staticmethod
    def test_cli_export_html_sandbox_no_prompt(temp_marimo_file: str) -> None:
        p = _run_export("html", temp_marimo_file, "--no-sandbox")
        _assert_success(p)


class TestExportPDF:
    @staticmethod
    def test_export_pdf_rasterize_outputs_default_enabled() -> None:
        rasterize_option = next(
            param for param in pdf.params if param.name == "rasterize_outputs"
        )
        assert isinstance(rasterize_option, click.Option)
        assert rasterize_option.default is True

    @staticmethod
    def test_export_pdf_raster_server_default_static() -> None:
        raster_server_option = next(
            param for param in pdf.params if param.name == "raster_server"
        )
        assert isinstance(raster_server_option, click.Option)
        assert raster_server_option.default == "static"

    @pytest.mark.skipif(
        DependencyManager.nbformat.has() and DependencyManager.nbconvert.has(),
        reason="This test expects PDF export deps to be missing.",
    )
    def test_export_pdf_missing_dependencies(
        self, temp_marimo_file: str
    ) -> None:
        output_file = temp_marimo_file.replace(".py", ".pdf")
        p = _run_export(
            "pdf",
            temp_marimo_file,
            "--output",
            output_file,
            "--no-sandbox",
            "--no-include-inputs",
        )
        _assert_failure(p)
        stderr = p.output
        assert "nbconvert" in stderr
        assert "pip install" in stderr

    @staticmethod
    def test_export_pdf_rasterize_requires_outputs(
        temp_marimo_file: str,
    ) -> None:
        output_file = temp_marimo_file.replace(".py", ".pdf")
        p = _run_export(
            "pdf",
            temp_marimo_file,
            "--output",
            output_file,
            "--no-include-outputs",
            "--rasterize-outputs",
            "--no-sandbox",
        )
        _assert_failure(p)
        stderr = p.output
        assert "Rasterization options require --include-outputs." in stderr

    @staticmethod
    def test_export_pdf_raster_scale_requires_outputs(
        temp_marimo_file: str,
    ) -> None:
        output_file = temp_marimo_file.replace(".py", ".pdf")
        p = _run_export(
            "pdf",
            temp_marimo_file,
            "--output",
            output_file,
            "--no-include-outputs",
            "--raster-scale",
            "2",
            "--no-sandbox",
        )
        _assert_failure(p)
        stderr = p.output
        assert "Rasterization options require --include-outputs." in stderr

    @staticmethod
    def test_export_pdf_raster_server_requires_outputs(
        temp_marimo_file: str,
    ) -> None:
        output_file = temp_marimo_file.replace(".py", ".pdf")
        p = _run_export(
            "pdf",
            temp_marimo_file,
            "--output",
            output_file,
            "--no-include-outputs",
            "--raster-server",
            "live",
            "--no-sandbox",
        )
        _assert_failure(p)
        stderr = p.output
        assert "Rasterization options require --include-outputs." in stderr

    @staticmethod
    def test_export_pdf_passes_preset_to_export_pipeline(
        temp_marimo_file: str,
        tmp_path: Path,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from marimo._cli.export.commands import pdf as pdf_command
        from marimo._export.requests import ExportResult

        output_file = tmp_path / "out.pdf"
        runner = CliRunner()
        mock_run_app = AsyncMock(
            return_value=ExportResult(
                contents=b"mock_pdf",
                download_filename="out.pdf",
                did_error=False,
            )
        )

        with (
            patch(
                "marimo._cli.export.commands.DependencyManager.require_many"
            ),
            patch(
                "marimo._export.file.export_pdf",
                mock_run_app,
            ),
        ):
            result = runner.invoke(
                pdf_command,
                [
                    "--output",
                    str(output_file),
                    "--as",
                    "slides",
                    "--no-sandbox",
                    "--no-include-outputs",
                    temp_marimo_file,
                ],
            )

        assert result.exit_code == 0
        assert output_file.read_bytes() == b"mock_pdf"
        assert mock_run_app.await_count == 1
        request = mock_run_app.await_args.args[0]
        assert request.options.preset == "slides"

    @staticmethod
    def test_export_pdf_slides_shows_live_raster_recommendation(
        temp_marimo_file: str,
        tmp_path: Path,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from marimo._cli.export.commands import pdf as pdf_command
        from marimo._export.requests import ExportResult

        output_file = tmp_path / "slides-tip.pdf"
        runner = CliRunner()
        mock_run_app = AsyncMock(
            return_value=ExportResult(
                contents=b"mock_pdf",
                download_filename="slides-tip.pdf",
                did_error=False,
            )
        )

        with (
            patch(
                "marimo._cli.export.commands.DependencyManager.require_many"
            ),
            patch(
                "marimo._cli.export.commands.DependencyManager.playwright.require"
            ),
            patch(
                "marimo._export.file.export_pdf",
                mock_run_app,
            ),
        ):
            result = runner.invoke(
                pdf_command,
                [
                    "--output",
                    str(output_file),
                    "--as",
                    "slides",
                    "--no-sandbox",
                    temp_marimo_file,
                ],
            )

        assert result.exit_code == 0
        assert "For --as=slides, prefer --raster-server=live" in result.output
        assert mock_run_app.await_count == 1
        request = mock_run_app.await_args.args[0]
        assert request.rasterization is not None
        assert request.rasterization.server_mode == "static"

    @staticmethod
    def test_export_pdf_defers_live_server_startup(
        temp_marimo_file: str,
        tmp_path: Path,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from marimo._cli.export.commands import pdf as pdf_command
        from marimo._export.requests import ExportResult

        output_file = tmp_path / "live.pdf"
        mock_export = AsyncMock(
            return_value=ExportResult(
                contents=b"mock_pdf",
                download_filename="live.pdf",
                did_error=False,
            )
        )

        with (
            patch(
                "marimo._cli.export.commands.DependencyManager.require_many"
            ),
            patch(
                "marimo._cli.export.commands.DependencyManager.playwright.require"
            ),
            patch(
                "marimo._export.file.export_pdf",
                mock_export,
            ),
            patch(
                "marimo._cli.export.live_notebook_server.LiveNotebookServer"
            ) as live_server,
        ):
            result = CliRunner().invoke(
                pdf_command,
                [
                    "--output",
                    str(output_file),
                    "--raster-server",
                    "live",
                    "--no-sandbox",
                    temp_marimo_file,
                ],
            )

        assert result.exit_code == 0
        request = mock_export.await_args.args[0]
        assert request.live_page_url is not None
        live_server.assert_not_called()

    @staticmethod
    def test_export_pdf_reports_empty_result_once(
        temp_marimo_file: str,
        tmp_path: Path,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from marimo._cli.export.commands import pdf as pdf_command

        with (
            patch(
                "marimo._cli.export.commands.DependencyManager.require_many"
            ),
            patch(
                "marimo._export.file.export_pdf",
                AsyncMock(return_value=None),
            ),
        ):
            result = CliRunner().invoke(
                pdf_command,
                [
                    "--output",
                    str(tmp_path / "empty.pdf"),
                    "--no-include-outputs",
                    "--no-sandbox",
                    temp_marimo_file,
                ],
            )

        assert result.exit_code != 0
        assert "Failed to export PDF." in result.output
        assert (
            "Failed to export PDF: Failed to export PDF." not in result.output
        )

    @staticmethod
    def test_export_pdf_shows_slides_hint_when_preset_missing(
        temp_marimo_file: str,
        tmp_path: Path,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from marimo._cli.export.commands import pdf as pdf_command
        from marimo._export.requests import ExportResult

        output_file = tmp_path / "hint.pdf"
        runner = CliRunner()
        mock_run_app = AsyncMock(
            return_value=ExportResult(
                contents=b"mock_pdf",
                download_filename="hint.pdf",
                did_error=False,
            )
        )

        with (
            patch(
                "marimo._cli.export.commands.DependencyManager.require_many"
            ),
            patch(
                "marimo._export.file.notebook_uses_slides_layout",
                return_value=True,
            ),
            patch(
                "marimo._export.file.export_pdf",
                mock_run_app,
            ),
        ):
            result = runner.invoke(
                pdf_command,
                [
                    "--output",
                    str(output_file),
                    "--no-sandbox",
                    "--no-include-outputs",
                    temp_marimo_file,
                ],
            )

        assert result.exit_code == 0
        assert "Use --as=slides for slide-style PDF export." in result.output
        assert mock_run_app.await_count == 1
        request = mock_run_app.await_args.args[0]
        assert request.options.preset == "document"

    @staticmethod
    def test_export_pdf_reports_stage_status_updates(
        temp_marimo_file: str,
        tmp_path: Path,
    ) -> None:
        from unittest.mock import AsyncMock, patch

        from marimo._cli.export.commands import pdf as pdf_command
        from marimo._export._status import PDFExportStatusEvent
        from marimo._export.requests import ExportResult

        output_file = tmp_path / "status.pdf"
        runner = CliRunner()

        async def fake_run_app(*args: Any, **kwargs: Any) -> ExportResult:
            del kwargs
            request = args[0]
            status_callback = request.status_callback
            status_callback(
                PDFExportStatusEvent(
                    phase="execute",
                    message="executing notebook...",
                )
            )
            status_callback(
                PDFExportStatusEvent(
                    phase="raster",
                    message="rasterizing interactive outputs...",
                    current=2,
                    total=7,
                )
            )
            status_callback(
                PDFExportStatusEvent(
                    phase="prepare",
                    message="serializing notebook for PDF rendering...",
                )
            )
            status_callback(
                PDFExportStatusEvent(
                    phase="render",
                    message="rendering PDF via WebPDF...",
                )
            )
            status_callback(
                PDFExportStatusEvent(
                    phase="complete",
                    message="done.",
                )
            )
            return ExportResult(
                contents=b"mock_pdf",
                download_filename="status.pdf",
                did_error=False,
            )

        mock_run_app = AsyncMock(side_effect=fake_run_app)

        with (
            patch(
                "marimo._cli.export.commands.DependencyManager.require_many"
            ),
            patch(
                "marimo._cli.export.commands.DependencyManager.playwright.require"
            ),
            patch(
                "marimo._export.file.export_pdf",
                mock_run_app,
            ),
        ):
            result = runner.invoke(
                pdf_command,
                [
                    "--output",
                    str(output_file),
                    "--no-sandbox",
                    temp_marimo_file,
                ],
            )

        assert result.exit_code == 0
        assert output_file.read_bytes() == b"mock_pdf"
        assert "Exporting PDF: executing notebook..." in result.output
        assert (
            "Exporting PDF: rasterizing interactive outputs [2/7]..."
            in result.output
        )
        assert (
            "Exporting PDF: serializing notebook for PDF rendering..."
            in result.output
        )
        assert "Exporting PDF: rendering PDF via WebPDF..." in result.output
        assert "Exporting PDF: done." in result.output
        assert mock_run_app.await_count == 1


def test_thumbnail_screenshots_from_a_selector_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from marimo._cli.export import thumbnail
    from marimo._utils.marimo_path import MarimoPath

    loops: dict[str, asyncio.AbstractEventLoop] = {}

    def record(name: str) -> Any:
        async def side_effect(*_: object, **__: object) -> Any:
            loops[name] = asyncio.get_running_loop()
            return mock.DEFAULT

        return side_effect

    playwright = mock.MagicMock()
    launch = playwright.chromium.launch = mock.AsyncMock(
        side_effect=record("launch")
    )
    page = launch.return_value.new_context.return_value.new_page.return_value
    page.screenshot.side_effect = record("screenshot")
    async_api = mock.MagicMock()
    async_api.async_playwright = fake_async_playwright(playwright)
    monkeypatch.setitem(sys.modules, "playwright.async_api", async_api)
    (tmp_path / "_static").mkdir()
    monkeypatch.setattr(thumbnail, "marimo_package_path", lambda: tmp_path)
    monkeypatch.setattr(
        thumbnail,
        "_render_html",
        mock.AsyncMock(side_effect=record("render"), return_value="<html>"),
    )
    notebook = tmp_path / "notebook.py"
    notebook.write_text("import marimo\n")

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(
            thumbnail._generate_thumbnails(
                notebooks=[MarimoPath(notebook)],
                width=1200,
                height=630,
                scale=1,
                timeout_ms=0,
                output=tmp_path / "thumbnail.png",
                overwrite=True,
                include_code=False,
                execute=False,
                notebook_args=(),
                continue_on_error=False,
                sandbox=None,
            )
        )
        # Sessions render on the caller's loop. Playwright objects only work
        # on the loop that started their driver.
        assert loops["render"] is runner.get_loop()
        assert loops["screenshot"] is loops["launch"]

    page.screenshot.assert_awaited_once_with(
        path=str(tmp_path / "thumbnail.png"), full_page=False
    )


@pytest.mark.skipif(
    not DependencyManager.playwright.has(),
    reason="This test requires playwright.",
)
@pytest.mark.skipif(
    DependencyManager.playwright.has()
    and not _playwright_browsers_installed(),
    reason="Playwright browsers are not installed.",
)
class TestExportThumbnail:
    def test_export_thumbnail(self, temp_marimo_file: str) -> None:
        p = _run_export("thumbnail", temp_marimo_file)
        _assert_success(p)

    def test_export_thumbnail_with_args(self, temp_marimo_file: str) -> None:
        p = _run_export("thumbnail", temp_marimo_file, "--", "--foo", "123")
        _assert_success(p)


class TestExportSession:
    @staticmethod
    def test_export_session(temp_marimo_file: str) -> None:
        p = _run_export("session", temp_marimo_file)
        _assert_success(p)

        session_file = get_session_cache_file(Path(temp_marimo_file))
        assert session_file.exists()
        data = json.loads(session_file.read_text(encoding="utf-8"))
        assert data["version"] == "1"
        assert len(data["cells"]) > 0

    @staticmethod
    def test_export_session_with_args(temp_marimo_file: str) -> None:
        p = _run_export("session", temp_marimo_file, "--", "--foo", "123")
        _assert_success(p)

        session_file = get_session_cache_file(Path(temp_marimo_file))
        assert session_file.exists()

    @staticmethod
    def test_export_session_default_skips_up_to_date(
        temp_marimo_file: str,
    ) -> None:
        p = _run_export("session", temp_marimo_file)
        _assert_success(p)

        session_file = get_session_cache_file(Path(temp_marimo_file))
        existing = json.loads(session_file.read_text(encoding="utf-8"))
        existing["custom"] = "keep-me"
        session_file.write_text(
            json.dumps(existing, indent=2), encoding="utf-8"
        )

        p = _run_export("session", temp_marimo_file)
        _assert_success(p)

        unchanged = json.loads(session_file.read_text(encoding="utf-8"))
        assert unchanged.get("custom") == "keep-me"
        assert "skip" in p.output

    @staticmethod
    def test_export_session_force_overwrite_rewrites_up_to_date(
        temp_marimo_file: str,
    ) -> None:
        p = _run_export("session", temp_marimo_file)
        _assert_success(p)

        session_file = get_session_cache_file(Path(temp_marimo_file))
        existing = json.loads(session_file.read_text(encoding="utf-8"))
        existing["custom"] = "remove-me"
        session_file.write_text(
            json.dumps(existing, indent=2), encoding="utf-8"
        )

        p = _run_export("session", temp_marimo_file, "--force-overwrite")
        _assert_success(p)

        data = json.loads(session_file.read_text(encoding="utf-8"))
        assert data["version"] == "1"
        assert len(data["cells"]) > 0
        assert "custom" not in data

    @staticmethod
    def test_export_session_default_overwrites_stale(
        temp_marimo_file: str,
    ) -> None:
        p = _run_export("session", temp_marimo_file)
        _assert_success(p)

        notebook_path = Path(temp_marimo_file)
        session_file = get_session_cache_file(notebook_path)
        before = json.loads(session_file.read_text(encoding="utf-8"))

        notebook_path.write_text(
            notebook_path.read_text(encoding="utf-8").replace(
                "slider = mo.ui.slider(0, 10)",
                "slider = mo.ui.slider(0, 11)",
            ),
            encoding="utf-8",
        )

        p = _run_export("session", temp_marimo_file)
        _assert_success(p)

        after = json.loads(session_file.read_text(encoding="utf-8"))
        assert [c["code_hash"] for c in before["cells"]] != [
            c["code_hash"] for c in after["cells"]
        ]

    def test_export_session_directory_default_skips_up_to_date(
        self,
        tmp_path: Path,
        temp_marimo_file: str,
    ) -> None:
        notebook_dir = tmp_path / "notebooks"
        notebook_dir.mkdir()
        code = Path(temp_marimo_file).read_text(encoding="utf-8")
        first = notebook_dir / "first.py"
        second = notebook_dir / "second.py"
        first.write_text(code, encoding="utf-8")
        second.write_text(code, encoding="utf-8")

        p = _run_export("session", str(first))
        _assert_success(p)

        first_session = get_session_cache_file(first)
        existing = json.loads(first_session.read_text(encoding="utf-8"))
        existing["custom"] = "keep-me"
        first_session.write_text(
            json.dumps(existing, indent=2), encoding="utf-8"
        )

        p = _run_export("session", str(notebook_dir))
        _assert_success(p)

        second_session = get_session_cache_file(second)
        first_data = json.loads(first_session.read_text(encoding="utf-8"))
        assert first_data.get("custom") == "keep-me"
        assert second_session.exists()
        data = json.loads(second_session.read_text(encoding="utf-8"))
        assert data["version"] == "1"

    @staticmethod
    def test_export_session_ignores_second_positional_target(
        temp_marimo_file: str,
        temp_async_marimo_file: str,
    ) -> None:
        p = _run_export(
            "session",
            temp_marimo_file,
            temp_async_marimo_file,
        )
        _assert_success(p)

        first_session = get_session_cache_file(Path(temp_marimo_file))
        second_session = get_session_cache_file(Path(temp_async_marimo_file))
        assert first_session.exists()
        assert not second_session.exists()

    @staticmethod
    def test_export_session_directory(
        tmp_path: Path,
        temp_marimo_file: str,
    ) -> None:
        notebook_dir = tmp_path / "notebooks"
        notebook_dir.mkdir()
        code = Path(temp_marimo_file).read_text(encoding="utf-8")
        first = notebook_dir / "first.py"
        second = notebook_dir / "second.py"
        first.write_text(code, encoding="utf-8")
        second.write_text(code, encoding="utf-8")

        p = _run_export("session", str(notebook_dir))
        _assert_success(p)

        first_session = get_session_cache_file(first)
        second_session = get_session_cache_file(second)
        assert first_session.exists()
        assert second_session.exists()

    @staticmethod
    def test_export_session_with_errors_writes_snapshot(
        temp_marimo_file_with_errors: str,
    ) -> None:
        p = _run_export("session", temp_marimo_file_with_errors)
        _assert_failure(p)

        session_file = get_session_cache_file(
            Path(temp_marimo_file_with_errors)
        )
        assert session_file.exists()

    @staticmethod
    def test_export_session_default_skips_if_previous_snapshot_has_errors(
        temp_marimo_file_with_errors: str,
    ) -> None:
        session_file = get_session_cache_file(
            Path(temp_marimo_file_with_errors)
        )

        first = _run_export("session", temp_marimo_file_with_errors)
        _assert_failure(first)
        assert session_file.exists()

        existing = json.loads(session_file.read_text(encoding="utf-8"))
        existing["custom"] = "should-be-overwritten"
        session_file.write_text(
            json.dumps(existing, indent=2),
            encoding="utf-8",
        )

        second = _run_export("session", temp_marimo_file_with_errors)
        _assert_success(second)
        assert "skip" in second.output
        unchanged = json.loads(session_file.read_text(encoding="utf-8"))
        assert unchanged.get("custom") == "should-be-overwritten"

    @staticmethod
    def test_export_session_continue_on_error_default(
        tmp_path: Path,
        temp_marimo_file: str,
        temp_marimo_file_with_errors: str,
    ) -> None:
        notebook_dir = tmp_path / "notebooks"
        notebook_dir.mkdir()
        good = notebook_dir / "good.py"
        bad = notebook_dir / "bad.py"
        good.write_text(
            Path(temp_marimo_file).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        bad.write_text(
            Path(temp_marimo_file_with_errors).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

        p = _run_export("session", str(notebook_dir))
        _assert_failure(p)

        good_session = get_session_cache_file(good)
        bad_session = get_session_cache_file(bad)
        assert good_session.exists()
        assert bad_session.exists()


class TestClickArgsParsing:
    """
    Tests below are technically testing Click more than Marimo. This was created as part of an investigation into
    the Click option to allow interspersed arguments or not, and the presence of "--" in the `args` parameter.

    In review, we discussed leaving some of the tests behind to continue illustrating. They can also act as a sort of
    sandbox to try alternative approaches.
    """

    @staticmethod
    def _params(
        command, expected_name, expected_args, expected_opt
    ) -> tuple[Any, ...]:
        return pytest.param(
            command,
            expected_name,
            expected_args,
            expected_opt,
            id=f"`test_command {' '.join(command)}`",
        )

    @pytest.mark.parametrize(
        (
            "command",
            "expected_name",
            "expected_args",
            "expected_opt",
        ),
        [
            _params(["nb.py"], "nb.py", (), False),
            _params(["--opt", "nb.py"], "nb.py", (), True),
            _params(["nb.py", "--opt"], "nb.py", (), True),
            _params(
                ["nb.py", "--", "--foo", "123"],
                "nb.py",
                ("--foo", "123"),
                False,
            ),
            _params(
                ["--opt", "nb.py", "--", "--foo", "123"],
                "nb.py",
                ("--foo", "123"),
                True,
            ),
            _params(
                ["nb.py", "--opt", "--", "--foo", "123"],
                "nb.py",
                ("--foo", "123"),
                True,
            ),
        ],
    )
    def test_click_args_parsing(
        self,
        command: list[str],
        expected_name: str,
        expected_args: tuple[str, ...],
        expected_opt: bool,
    ) -> None:
        @click.command("test_command")
        @click.argument("name")
        @click.option("--opt/--no-opt", default=False)
        @click.argument("args", nargs=-1, type=click.UNPROCESSED)
        def test_command(
            name: str, opt: bool, args: tuple[str, ...]
        ) -> tuple[str, tuple[str, ...], bool]:
            return name, args, opt

        assert test_command.main(command, standalone_mode=False) == (
            expected_name,
            expected_args,
            expected_opt,
        )
