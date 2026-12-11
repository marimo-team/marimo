# Copyright 2026 Marimo. All rights reserved.
"""
Crude CLI tests

Requires frontend to be built
"""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock, patch

import click
import pytest
from click.testing import CliRunner

from marimo._ast import codegen
from marimo._ast.cell import CellConfig
from marimo._cli.cli import (
    _collect_marimo_files,
    _create_run_workspace,
    _split_run_paths_and_args,
    main as cli_main,
)
from marimo._cli.containers.engine import (
    CleanupComplete,
    ContainerIdentity,
    EngineFailure,
    LaunchRequest,
    StartFailure,
    WorkloadExit,
)
from marimo._config.manager import get_default_config_manager
from marimo._dependencies.dependencies import DependencyManager
from marimo._server.workspace import (
    DirectoryWorkspace,
    EmptyWorkspace,
    FixedFilesWorkspace,
)
from marimo._templates import get_version
from marimo._utils.env import is_env_true
from marimo._utils.net import find_free_port
from marimo._utils.platform import is_windows
from marimo._utils.toml import toml_reader

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

HAS_UV = DependencyManager.which("uv")
HAS_ZMQ = DependencyManager.zmq.has()

DIR_PATH = os.path.dirname(os.path.realpath(__file__))

# Match the CLI's default IPv4 binding so probes don't try IPv6 first.
DEFAULT_HOST = "127.0.0.1"


def _is_win32() -> bool:
    return sys.platform == "win32"


def _can_access_pypi() -> bool:
    try:
        pypi_url = "https://pypi.org/pypi/marimo/json"
        with urllib.request.urlopen(pypi_url, timeout=5):
            return True
    except urllib.error.URLError:
        return False


@contextlib.contextmanager
def _patch_signals_win32() -> Iterator[None]:
    old_handler: Any = None
    try:
        if _is_win32():
            old_handler = signal.signal(signal.SIGINT, lambda *_: ...)
        yield
    finally:
        if old_handler is not None:
            signal.signal(signal.SIGINT, old_handler)


def _interrupt(process: subprocess.Popen[Any]) -> None:
    if _is_win32():
        os.kill(process.pid, signal.CTRL_C_EVENT)
    else:
        os.kill(process.pid, signal.SIGINT)


def _confirm_shutdown(process: subprocess.Popen[Any]) -> None:
    if _is_win32():
        process.stdin.write(b"y\r\n")
    else:
        process.stdin.write(b"y\n")
    process.stdin.flush()


def _check_shutdown(
    process: subprocess.Popen[Any],
    check_fn: Callable[[int], bool] | None = None,
) -> None:
    max_tries = 3
    tries = 0
    while process.poll() is None and tries < max_tries:
        time.sleep(1)
        tries += 1
    if check_fn is None:
        assert process.poll() == 0
    else:
        assert check_fn(process.poll())


def _try_fetch(
    port: int,
    host: str = DEFAULT_HOST,
    token: str | None = None,
    *,
    timeout: float = 60,
) -> bytes | None:
    import http.cookiejar

    # Cold sandbox installs and remote notebooks can take longer than the
    # usual server startup, especially on macOS CI runners.
    deadline = time.monotonic() + timeout
    err: Exception | None = None
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            url = f"http://{host}:{port}"
            if token is not None:
                url = f"{url}?access_token={token}"
            # The server 303-redirects `/?access_token=...` to strip the
            # token from the URL, attaching the session cookie to the
            # redirect. Use a cookie-aware opener so the follow-up request
            # carries that cookie and lands on the authenticated page
            # instead of the login screen.
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
            )
            with opener.open(url, timeout=min(5, remaining)) as response:
                return response.read()
        except Exception as e:
            err = e
            time.sleep(min(0.6, max(0, deadline - time.monotonic())))
    print(f"Failed to fetch contents within {timeout}s: {err}")
    return None


@pytest.mark.parametrize(
    ("ready_after", "request_duration"),
    [(0, 0), (15, 0), (None, 0), (None, 5)],
)
def test_try_fetch_waits_for_startup(
    ready_after: int | None,
    request_duration: int,
) -> None:
    elapsed = 0.0

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    def open_url(url: str, *, timeout: float = 5) -> Any:
        assert url == f"http://{DEFAULT_HOST}:2718?access_token=secret"
        assert 0 < timeout <= 5
        if request_duration:
            sleep(min(request_duration, timeout))
            raise TimeoutError("Request timed out")
        if ready_after is None or elapsed < ready_after:
            raise urllib.error.URLError("Connection refused")
        return response

    with (
        patch.object(
            sys.modules[__name__],
            "time",
            SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep),
        ),
        patch("urllib.request.build_opener") as build_opener,
    ):
        response = build_opener.return_value.open.return_value
        response.__enter__.return_value = response
        response.read.return_value = b"ready"
        build_opener.return_value.open.side_effect = open_url
        contents = _try_fetch(2718, token="secret")

    if ready_after is None:
        assert contents is None
        assert elapsed == 60
    else:
        assert contents == b"ready"
        assert ready_after <= elapsed < ready_after + 0.6


def _check_started(port: int, host: str = DEFAULT_HOST) -> bytes | None:
    assert _try_fetch(port, host) is not None


def _temp_run_file(directory: tempfile.TemporaryDirectory[str]) -> str:
    filecontents = codegen.generate_filecontents(
        codes=["import marimo as mo"],
        names=["one"],
        cell_configs=[CellConfig()],
    )
    path = Path(directory.name) / "run.py"
    path.write_text(filecontents, encoding="utf-8")
    return str(path)


def _check_contents(
    p: subprocess.Popen[Any],  # type: ignore
    phrase: bytes,
    contents: bytes | None,
) -> None:
    try:
        assert contents is not None, contents
        assert phrase in contents, contents
    finally:
        p.kill()


def _get_port() -> int:
    return find_free_port(2718, attempts=25, addr=DEFAULT_HOST)


def _read_toml(filepath: Path) -> dict[str, Any] | None:
    if not filepath.exists():
        return None
    return toml_reader.read(filepath)


def _write_temp_notebook(notebook: str, tmp_dir: Path) -> Path:
    tmp_file = tmp_dir / "notebook.py"
    content = inspect.cleandoc(notebook)
    with open(tmp_file, "w") as f:
        f.write(content)
    return tmp_file


@pytest.fixture
def temp_marimo_file_with_inline_metadata(
    tmp_path: Path,
) -> str:
    tmp_file = _write_temp_notebook(
        """
        # /// script
        # requires-python = ">=3.11"
        # dependencies = ["polars"]
        # ///

        import marimo
        app = marimo.App()

        @app.cell
        def __():
            import marimo as mo
            return mo,

        @app.cell
        def __(mo):
            slider = mo.ui.slider(0, 10)
            return slider,

        if __name__ == "__main__":
            app.run()
        """,
        tmp_path,
    )
    return str(tmp_file)


@pytest.fixture
def temp_non_marimo_file(tmp_path: Path) -> str:
    tmp_file = _write_temp_notebook(
        """
        import numpy as np

        np.random.seed(42)

        if __name__ == "__main__":
            print("This is a non-marimo file.")
        """,
        tmp_path,
    )
    return str(tmp_file)


@pytest.fixture
def temp_non_marimo_file_with_marimo(tmp_path: Path) -> str:
    tmp_file = _write_temp_notebook(
        """
        import numpy as np
        import marimo as mo

        if __name__ == "__main__":
            print("This is a non-marimo file with a marimo import.")
        """,
        tmp_path,
    )
    return str(tmp_file)


@pytest.fixture
def temp_text_file(tmp_path: Path) -> str:
    tmp_file = _write_temp_notebook(
        """
        This is a syntax invalid file.
        """,
        tmp_path,
    )
    return str(tmp_file)


@pytest.fixture(
    params=[
        "temp_marimo_file_with_inline_metadata",
        "temp_non_marimo_file",
        "temp_non_marimo_file_with_marimo",
        "temp_text_file",
    ]
)
def temp_possible_file(request: Any) -> str:
    return request.getfixturevalue(request.param)


def test_cli_help_exit_code() -> None:
    # smoke test: makes sure CLI starts
    # helpful for catching issues related to
    p = subprocess.run(["marimo", "--help"])
    assert p.returncode == 0


@pytest.mark.parametrize(
    ("mode", "options", "enabled"),
    [
        ("edit", [], False),
        ("edit", ["--trace-host-events"], True),
        ("run", ["--trace-host-events"], True),
        ("edit", ["--log-level", "DEBUG"], False),
        ("edit", ["--development-mode"], False),
    ],
)
def test_cli_trace_host_events(
    mode: str, options: list[str], enabled: bool
) -> None:
    from marimo._config.settings import GlobalSettings

    settings = GlobalSettings()
    with (
        patch("marimo._cli.cli.GLOBAL_SETTINGS", settings),
        patch("marimo._loggers.set_level"),
        patch("marimo._cli.containers.launcher._run_request") as launch,
    ):
        result = CliRunner().invoke(
            cli_main,
            [*options, mode, "https://example.com/notebook.py", "--untrusted"],
        )
    assert result.exit_code == 0, result.output
    assert settings.TRACE_HOST_EVENTS is enabled
    child_argv = launch.call_args.args[0].argv
    assert (
        "--trace-host-events" in child_argv[: child_argv.index(mode)]
    ) is enabled


def test_cli_help_colored_output() -> None:
    """Test that help output renders correctly with colored classes."""
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    # Verify key sections appear in output
    assert "Usage:" in result.output or "Usage" in result.output
    assert "Options" in result.output
    assert "Commands" in result.output

    # Test subcommand help as well
    result = runner.invoke(main, ["export", "--help"])
    assert result.exit_code == 0
    assert "Usage" in result.output
    assert "Options" in result.output

    # Test with colors enabled by re-resolving _style to a color-aware
    # implementation. _style is bound once at import time based on
    # _USE_COLOR, so we need to swap it directly.
    import marimo._cli.print as print_module

    original_style = print_module._style
    try:
        print_module._style = print_module._ansi_style
        result_color = runner.invoke(main, ["--help"], color=True)
        assert result_color.exit_code == 0
        # Verify ANSI escape codes are present when colors are enabled
        # \033[ is the ANSI escape sequence prefix
        assert "\033[" in result_color.output, (
            "Expected ANSI color codes in help output"
        )
    finally:
        print_module._style = original_style


def test_cli_unknown_command_uses_compact_error() -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["xport"])
    assert result.exit_code == 2
    assert "error: unrecognized command 'xport'" in result.output
    assert "tip: a similar command exists: 'export'" in result.output
    assert "Usage: main [OPTIONS] COMMAND [ARGS]..." in result.output
    assert "For more information, try '--help'." in result.output
    assert "Commands:" not in result.output


def test_cli_nested_unknown_command_uses_compact_error() -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["export", "hxml"])
    assert result.exit_code == 2
    assert "error: unrecognized command 'hxml'" in result.output
    assert "tip: a similar command exists: 'html'" in result.output
    assert "Usage: main export [OPTIONS] COMMAND [ARGS]..." in result.output
    assert "For more information, try '--help'." in result.output
    assert "Commands:" not in result.output


def test_cli_long_option_typo_uses_compact_error() -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["edit", "--hedlss"])
    assert result.exit_code == 2
    assert "error: unexpected argument '--hedlss' found" in result.output
    assert "tip: some similar arguments exist:" in result.output
    assert "'--headless'" in result.output
    assert "Usage: main edit [OPTIONS] [NAME] [ARGS]..." in result.output
    assert "For more information, try '--help'." in result.output
    assert "Options:" not in result.output


def test_cli_short_option_typo_suggests_case_variant() -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["run", "-P", "notebook.py"])
    assert result.exit_code == 2
    assert "error: unexpected argument '-P' found" in result.output
    assert "tip: a similar argument exists: '-p'" in result.output
    assert "Usage: main run [OPTIONS] NAME [ARGS]..." in result.output


def test_cli_short_option_typo_without_clear_match_has_no_tip() -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["run", "-Z", "notebook.py"])
    assert result.exit_code == 2
    assert "error: unexpected argument '-Z' found" in result.output
    assert "tip: a similar argument exists:" not in result.output
    assert "Usage: main run [OPTIONS] NAME [ARGS]..." in result.output


def test_cli_missing_argument_uses_compact_error() -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    result = runner.invoke(main, ["run"])
    assert result.exit_code == 2
    assert "error: missing argument 'NAME'" in result.output
    assert "Usage: main run [OPTIONS] NAME [ARGS]..." in result.output
    assert "For more information, try '--help'." in result.output
    assert "Options:" not in result.output


@pytest.mark.parametrize("source", ["default", "file", "environment", "cli"])
def test_cli_edit_checks_for_updates_after_preflight(source: str) -> None:
    from click.testing import CliRunner

    from marimo._cli.cli import main

    runner = CliRunner()
    events: list[str] = []

    with (
        runner.isolated_filesystem(),
        patch.dict(os.environ),
        patch(
            "marimo._cli.cli.prompt_run_in_container",
            return_value=False,
        ),
        patch(
            "marimo._utils.platform.check_shared_memory_available",
            return_value=(True, None),
        ),
        patch(
            "marimo._cli.cli.check_for_updates",
            side_effect=lambda *_args, **_kwargs: events.append("update"),
        ),
        patch(
            "marimo._cli.cli.start",
            side_effect=lambda *_args, **_kwargs: events.append("start"),
        ),
    ):
        from marimo._config.utils import get_user_config_path

        get_user_config_path.cache_clear()
        os.environ.pop("MARIMO_SKIP_UPDATE_CHECK", None)
        os.environ.pop("MARIMO_SERVER_SKIP_UPDATE_CHECK", None)
        if source == "environment":
            os.environ["MARIMO_SERVER_SKIP_UPDATE_CHECK"] = "true"
        Path(".marimo.toml").write_text("")
        if source == "file":
            os.environ.pop("MARIMO_SERVER_SKIP_UPDATE_CHECK", None)
            Path(".marimo.toml").write_text(
                "[server]\nskip_update_check = true\n"
            )
        args = ["edit", "notebook.py", "--headless", "--no-token"]
        if source == "cli":
            args.append("--skip-update-check")
        result = runner.invoke(main, args)

    assert result.exit_code == 0
    assert events == (
        ["update", "start"] if source == "default" else ["start"]
    )


def test_cli_edit_none() -> None:
    # smoke test: makes sure CLI starts and has basic things we expect
    # helpful for catching issues related to
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "home"', contents)
    _check_contents(
        p,
        f'"version": "{get_version()}"'.encode(),
        contents,
    )
    _check_contents(p, b'"serverToken": ', contents)


def test_cli_edit_token() -> None:
    # smoke test: makes sure CLI starts and has basic things we expect
    # helpful for catching issues related to
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "-p",
            str(port),
            "--headless",
            "--token-password",
            "secret",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port, token="secret")
    _check_contents(p, b'"mode": "home"', contents)
    _check_contents(
        p,
        f'"version": "{get_version()}"'.encode(),
        contents,
    )
    _check_contents(p, b'"serverToken": ', contents)


def test_cli_edit_token_password_file_stdin() -> None:
    # Test reading token password from stdin using --token-password-file -
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "-p",
            str(port),
            "--headless",
            "--token-password-file",
            "-",
            "--skip-update-check",
        ],
        stdin=subprocess.PIPE,
    )
    if p.stdin:
        p.stdin.write(b"secret_from_stdin")
        p.stdin.close()

    contents = _try_fetch(port, token="secret_from_stdin")
    _check_contents(p, b'"mode": "home"', contents)
    _check_contents(
        p,
        f'"version": "{get_version()}"'.encode(),
        contents,
    )
    _check_contents(p, b'"serverToken": ', contents)


def test_cli_edit_token_password_mutual_exclusivity() -> None:
    # Test that --token-password and --token-password-file are mutually exclusive
    result = subprocess.run(
        [
            "marimo",
            "edit",
            "--headless",
            "--token-password",
            "secret1",
            "--token-password-file",
            "-",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert (
        "mutually exclusive" in result.stderr.lower()
        or "only one of" in result.stderr.lower()
    )


def test_cli_run_token_password_file_stdin(tmp_path: Path) -> None:
    # Test stdin with run command using --token-password-file -
    tmp_file = _write_temp_notebook(
        """
        import marimo
        app = marimo.App()
        """,
        tmp_path,
    )
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            tmp_file,
            "-p",
            str(port),
            "--headless",
            "--token",
            "--token-password-file",
            "-",
        ],
        stdin=subprocess.PIPE,
    )
    if p.stdin:
        p.stdin.write(b"run_secret")
        p.stdin.close()

    contents = _try_fetch(port, token="run_secret")
    _check_contents(p, b'"appConfig":', contents)


def test_cli_edit_token_password_file_path() -> None:
    # Test reading token password from a file path
    with tempfile.NamedTemporaryFile(
        mode="w", delete=False, suffix=".txt"
    ) as password_file:
        password_file.write("file_secret")
        password_file_path = password_file.name

    try:
        port = _get_port()
        p = subprocess.Popen(
            [
                "marimo",
                "edit",
                "-p",
                str(port),
                "--headless",
                "--token-password-file",
                password_file_path,
                "--skip-update-check",
            ],
        )

        contents = _try_fetch(port, token="file_secret")
        _check_contents(p, b'"mode": "home"', contents)
        _check_contents(
            p,
            f'"version": "{get_version()}"'.encode(),
            contents,
        )
        _check_contents(p, b'"serverToken": ', contents)
    finally:
        os.unlink(password_file_path)


def test_cli_edit_token_password_file_not_found() -> None:
    # Test that a non-existent file raises an error
    result = subprocess.run(
        [
            "marimo",
            "edit",
            "--headless",
            "--token-password-file",
            "/nonexistent/path/to/password.txt",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "not found" in result.stderr.lower()


def test_cli_edit_token_password_file_empty() -> None:
    # Test that an empty file raises an error
    with tempfile.NamedTemporaryFile(
        mode="w", delete=False, suffix=".txt"
    ) as password_file:
        # Write nothing to the file
        password_file_path = password_file.name

    try:
        result = subprocess.run(
            [
                "marimo",
                "edit",
                "--headless",
                "--token-password-file",
                password_file_path,
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "no token password" in result.stderr.lower()
    finally:
        os.unlink(password_file_path)


def test_cli_edit_directory() -> None:
    d = tempfile.TemporaryDirectory()
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            d.name,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "home"', contents)
    _check_contents(
        p,
        f'"version": "{get_version()}"'.encode(),
        contents,
    )
    _check_contents(p, b'"serverToken": ', contents)


def test_cli_edit_new_file() -> None:
    d = tempfile.TemporaryDirectory()
    path = os.path.join(d.name, "new.py")
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            path,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)
    _check_contents(p, b'"serverToken": ', contents)


def test_cli_edit_markdown_no_config_warnings() -> None:
    """Markdown frontmatter metadata should not produce config warnings.

    Regression test for https://github.com/marimo-team/marimo/issues/8259
    """
    d = tempfile.TemporaryDirectory()
    path = os.path.join(d.name, "notebook.md")
    with open(path, "w") as f:
        f.write(
            "---\n"
            "title: My Notebook\n"
            "author: Test Author\n"
            'description: "A test notebook"\n'
            "---\n\n"
            "```python {.marimo}\n"
            "x = 1\n"
            "```\n"
        )

    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            path,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ],
        stderr=subprocess.PIPE,
    )
    contents = _try_fetch(port)
    assert contents is not None
    p.kill()
    _, stderr = p.communicate(timeout=5)
    assert b"Unrecognized key" not in stderr


def test_cli_edit_with_additional_args(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
            "--",
            "-a=foo",
            "--b=bar",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)


@pytest.mark.skipif(
    condition=not _can_access_pypi() or is_windows(),
    reason="update check won't work without access to pypi, or on Windows",
)
def test_cli_edit_update_check(tmp_path: Path) -> None:
    port = _get_port()
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path)}
    env.pop("MARIMO_SKIP_UPDATE_CHECK", None)
    env.pop("MARIMO_SERVER_SKIP_UPDATE_CHECK", None)
    p = subprocess.Popen(
        ["marimo", "edit", "-p", str(port), "--headless", "--no-token"],
        env=env,
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "home"', contents)

    state_contents = _read_toml(tmp_path / "marimo" / "state.toml")
    assert state_contents is not None
    assert state_contents.get("last_checked_at") is not None


@pytest.mark.skipif(
    condition=not _can_access_pypi(),
    reason="update check skip is only detectable if pypi is accessible",
)
def test_cli_edit_skip_update_check(tmp_path: Path) -> None:
    port = _get_port()
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path)}
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ],
        env=env,
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "home"', contents)

    state_contents = _read_toml(tmp_path / "marimo" / "state.toml")
    assert (
        state_contents is None or state_contents.get("last_checked_at") is None
    )


@pytest.mark.parametrize("stdin", ["", "Plot a sine wave"])
def test_cli_new_creates_empty_notebook(stdin: str) -> None:
    with patch("marimo._cli.cli.start") as start:
        result = CliRunner().invoke(
            cli_main, ["new", "--no-sandbox", "--headless"], input=stdin
        )

    assert result.exit_code == 0, result.output
    start.assert_called_once()
    assert isinstance(start.call_args.kwargs["workspace"], EmptyWorkspace)


@pytest.mark.parametrize("prompt", ["Plot a sine wave", "prompt.txt"])
def test_cli_new_rejects_prompt(prompt: str) -> None:
    with patch("marimo._cli.cli.start") as start:
        result = CliRunner().invoke(cli_main, ["new", prompt])

    assert result.exit_code == 2
    assert "unexpected extra argument" in result.output.lower()
    start.assert_not_called()


def test_cli_new() -> None:
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "new", "-p", str(port), "--headless", "--no-token"]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)
    _check_contents(p, b'"serverToken": ', contents)


@pytest.mark.skipif(
    _is_win32(),
    reason="Parent polling is Unix-only (relies on getppid/killpg)",
)
def test_cli_kernel_killed_when_server_killed() -> None:
    """Orphaned kernels should self-terminate via the parent poller."""
    import psutil
    from websockets.sync.client import connect

    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "new", "-p", str(port), "--headless", "--no-token"]
    )
    try:
        assert _try_fetch(port) is not None
        # Opening a WebSocket causes the server to spawn a kernel process.
        with connect(f"ws://{DEFAULT_HOST}:{port}/ws?session_id=s1"):
            server = psutil.Process(p.pid)
            deadline = time.time() + 10
            kernel_pids: list[int] = []
            while time.time() < deadline:
                kernel_pids = [c.pid for c in server.children()]
                if kernel_pids:
                    break
                time.sleep(0.2)
            assert kernel_pids, "expected kernel child process to be spawned"

        # Kill only the server; the kernel's parent poller should notice.
        p.kill()
        p.wait(timeout=5)

        deadline = time.time() + 10
        while time.time() < deadline and any(
            psutil.pid_exists(pid) for pid in kernel_pids
        ):
            time.sleep(0.2)

        still_alive = [pid for pid in kernel_pids if psutil.pid_exists(pid)]
        assert not still_alive, (
            f"kernel pids {still_alive} still alive after server killed"
        )
    finally:
        with contextlib.suppress(Exception):
            p.kill()


@pytest.mark.skipif(
    _is_win32(),
    reason="Parent polling is Unix-only (relies on getppid/killpg)",
)
def test_cli_server_exits_when_ancestor_pid_dies(
    temp_marimo_file: str,
) -> None:
    """When MARIMO_ANCESTOR_PID points at a process that dies, the server's
    ancestor poller should shut the server down.

    This is the mechanism the single-file sandbox relies on to clean up the
    inner marimo (and its kernel) when the outer CLI is SIGKILLed — we can't
    exercise that end-to-end here because the sandbox's inner marimo is
    installed fresh by uv from PyPI (not the PR's source), so any changes
    under test wouldn't be present in the inner process. Testing the
    mechanism directly avoids that."""
    fake_ancestor = subprocess.Popen(["sleep", "60"])
    env = os.environ.copy()
    env["MARIMO_ANCESTOR_PID"] = str(fake_ancestor.pid)

    port = _get_port()
    # start_new_session so the poller's killpg doesn't touch pytest.
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--no-token",
        ],
        env=env,
        start_new_session=True,
    )
    try:
        assert _try_fetch(port) is not None

        fake_ancestor.kill()
        fake_ancestor.wait(timeout=5)

        # Poller ticks every 1s; give it a generous window.
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pytest.fail("server did not exit after ancestor died")
    finally:
        with contextlib.suppress(Exception):
            fake_ancestor.kill()
        with contextlib.suppress(Exception):
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)


def test_cli_run(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "run", temp_marimo_file, "-p", str(port), "--headless"]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "read"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)


def test_cli_run_directory_gallery() -> None:
    directory = tempfile.TemporaryDirectory()
    _temp_run_file(directory)
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "run", directory.name, "-p", str(port), "--headless"]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "gallery"', contents)


@pytest.mark.skipif(
    not (HAS_UV and HAS_ZMQ),
    reason="uv and pyzmq are required for multi-sandbox tests",
)
def test_cli_run_directory_gallery_with_sandbox() -> None:
    """Test that gallery mode works with --sandbox flag."""
    directory = tempfile.TemporaryDirectory()
    _temp_run_file(directory)
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            directory.name,
            "--sandbox",
            "-p",
            str(port),
            "--headless",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "gallery"', contents)


def test_cli_run_directory_gallery_rejects_check() -> None:
    directory = tempfile.TemporaryDirectory()
    _temp_run_file(directory)
    result = subprocess.run(
        ["marimo", "run", directory.name, "--check"],
        capture_output=True,
        text=True,
    )
    output = result.stderr + result.stdout
    assert result.returncode != 0
    assert (
        "--check is only supported when running a single notebook file"
        in output
    )


def test_cli_run_directory_gallery_can_open_file() -> None:
    directory = tempfile.TemporaryDirectory()
    _temp_run_file(directory)
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "run", directory.name, "-p", str(port), "--headless"]
    )
    try:
        contents = _try_fetch(port)
        assert contents is not None
        assert b'"mode": "gallery"' in contents

        url = f"http://{DEFAULT_HOST}:{port}/?file=run.py"
        notebook_contents = urllib.request.urlopen(url).read()
        assert b'"mode": "read"' in notebook_contents
    finally:
        p.kill()


def test_cli_run_multiple_files_gallery() -> None:
    directory = tempfile.TemporaryDirectory()
    filecontents = codegen.generate_filecontents(
        codes=["import marimo as mo"],
        names=["one"],
        cell_configs=[CellConfig()],
    )
    file_one = Path(directory.name) / "one.py"
    file_two = Path(directory.name) / "two.py"
    file_one.write_text(filecontents, encoding="utf-8")
    file_two.write_text(filecontents, encoding="utf-8")
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            str(file_one),
            str(file_two),
            "-p",
            str(port),
            "--headless",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "gallery"', contents)


@pytest.mark.skipif(
    not (HAS_UV and HAS_ZMQ),
    reason="uv and pyzmq are required for multi-sandbox tests",
)
def test_cli_run_directory_gallery_sandbox_can_open_file() -> None:
    """Test that individual notebooks can be opened from gallery in sandbox mode."""
    directory = tempfile.TemporaryDirectory()
    _temp_run_file(directory)
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            directory.name,
            "--sandbox",
            "-p",
            str(port),
            "--headless",
        ]
    )
    try:
        contents = _try_fetch(port)
        assert contents is not None
        assert b'"mode": "gallery"' in contents

        # Open a specific notebook from gallery
        url = f"http://{DEFAULT_HOST}:{port}/?file=run.py"
        notebook_contents = urllib.request.urlopen(url).read()
        assert b'"mode": "read"' in notebook_contents
    finally:
        p.kill()


@pytest.mark.skipif(
    not (HAS_UV and HAS_ZMQ),
    reason="uv and pyzmq are required for multi-sandbox tests",
)
def test_cli_run_multiple_files_gallery_sandbox() -> None:
    """Test gallery mode with multiple explicit files and --sandbox."""
    directory = tempfile.TemporaryDirectory()
    filecontents = codegen.generate_filecontents(
        codes=["import marimo as mo"],
        names=["one"],
        cell_configs=[CellConfig()],
    )
    file_one = Path(directory.name) / "one.py"
    file_two = Path(directory.name) / "two.py"
    file_one.write_text(filecontents, encoding="utf-8")
    file_two.write_text(filecontents, encoding="utf-8")
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            str(file_one),
            str(file_two),
            "--sandbox",
            "-p",
            str(port),
            "--headless",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "gallery"', contents)


def test_collect_marimo_files_includes_markdown(
    tmp_path: Path,
) -> None:
    md_file = tmp_path / "notebook.md"
    md_file.write_text("---\nmarimo-version: 0.1.0\n---\n", encoding="utf-8")
    collected = _collect_marimo_files([str(tmp_path)])
    assert str(md_file) in {file.path for file in collected.files}


def test_collect_marimo_files_excludes_marimo_generated_markdown(
    tmp_path: Path,
) -> None:
    py_file = tmp_path / "notebook.py"
    py_file.write_text("import marimo\napp = marimo.App()\n", encoding="utf-8")

    md_file = tmp_path / "notes.md"
    md_file.write_text("---\nmarimo-version: 0.1.0\n---\n", encoding="utf-8")

    marimo_dir = tmp_path / "__marimo__"
    marimo_dir.mkdir()
    generated_md = marimo_dir / "notebook.md"
    generated_md.write_text(
        "---\nmarimo-version: 0.1.0\n---\n", encoding="utf-8"
    )

    collected = _collect_marimo_files([str(tmp_path)])
    paths = {file.path for file in collected.files}

    assert str(py_file) in paths
    assert str(md_file) in paths
    assert str(generated_md) not in paths


def test_create_run_workspace_watch_single_directory_is_lazy(
    tmp_path: Path,
) -> None:
    (tmp_path / "one.py").write_text(
        "import marimo\napp = marimo.App()\n", encoding="utf-8"
    )

    workspace = _create_run_workspace([str(tmp_path)], watch=True)
    assert isinstance(workspace, DirectoryWorkspace)
    assert workspace.include_markdown is True


def test_create_run_workspace_no_watch_single_directory_is_static(
    tmp_path: Path,
) -> None:
    (tmp_path / "one.py").write_text(
        "import marimo\napp = marimo.App()\n", encoding="utf-8"
    )

    workspace = _create_run_workspace([str(tmp_path)], watch=False)
    assert isinstance(workspace, FixedFilesWorkspace)


def test_create_run_workspace_watch_mixed_paths_is_static(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "gallery"
    directory.mkdir()
    (directory / "one.py").write_text(
        "import marimo\napp = marimo.App()\n", encoding="utf-8"
    )
    standalone = tmp_path / "standalone.py"
    standalone.write_text(
        "import marimo\napp = marimo.App()\n", encoding="utf-8"
    )

    workspace = _create_run_workspace(
        [str(directory), str(standalone)], watch=True
    )
    assert isinstance(workspace, FixedFilesWorkspace)


def test_cli_run_with_show_code(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--include-code",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "read"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)


def test_cli_run_with_additional_args(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--",
            "-a=foo",
            "--b=bar",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "read"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)


def test_cli_tutorial() -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "tutorial",
            "intro",
            "-p",
            str(port),
            "--headless",
            "--no-token",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)
    _check_contents(p, b"intro.py", contents)


def test_cli_md_tutorial() -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "tutorial",
            "markdown-format",
            "-p",
            str(port),
            "--headless",
            "--no-token",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)
    _check_contents(p, b"markdown-format.md", contents)


def test_cli_md_run(temp_md_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "run", temp_md_marimo_file, "-p", str(port), "--headless"]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "read"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)


def test_cli_md_edit(temp_md_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_md_marimo_file,
            "-p",
            str(port),
            "--no-token",
            "--headless",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)
    _check_contents(p, f'"version": "{get_version()}"'.encode(), contents)


def test_cli_custom_host() -> None:
    port = _get_port()
    host = "localhost"
    p = subprocess.Popen(
        [
            "marimo",
            "tutorial",
            "intro",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--host",
            host,
        ]
    )
    contents = _try_fetch(port, host)
    _check_contents(p, b'"mode": "edit"', contents)


@pytest.mark.skipif(not HAS_UV, reason="uv is required for sandbox tests")
def test_cli_sandbox_edit(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--sandbox",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b"edit", contents)


@pytest.mark.skipif(not HAS_UV, reason="uv is required for sandbox tests")
def test_cli_sandbox_edit_no_prompt(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--no-sandbox",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b"edit", contents)


@pytest.mark.parametrize("command", ["edit", "run"])
@pytest.mark.parametrize(
    ("options", "backend"),
    [
        (["--sandbox"], "uv"),
        (["--sandbox=uv"], "uv"),
        (["--sandbox=pixi"], "pixi"),
        (["--sandbox", "uv"], "uv"),
        (["--sandbox", "pixi"], "pixi"),
    ],
)
def test_cli_sandbox_selects_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    options: list[str],
    backend: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    notebook_dir = tmp_path / "notebooks"
    notebook_dir.mkdir()
    (notebook_dir / "nb.py").write_text(
        codegen.generate_filecontents(
            codes=["import marimo as mo"],
            names=["one"],
            cell_configs=[CellConfig()],
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MARIMO_SERVER_OVERLAY", "1")
    with patch("marimo._cli.cli.start") as start_server:
        result = CliRunner().invoke(
            cli_main, [command, *options, "notebooks", "--headless"]
        )
    assert result.exit_code == 0, result.output
    assert start_server.call_args.kwargs["sandbox"] == backend
    assert start_server.call_args.kwargs["workspace"].directory == str(
        notebook_dir
    )


@pytest.fixture(scope="module")
def bare_marimo_python(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A real marimo installation without server tools or test dependencies."""
    root = tmp_path_factory.mktemp("bare-marimo")
    python = root / ("Scripts/python.exe" if _is_win32() else "bin/python")
    subprocess.run(
        ["uv", "venv", "--python", sys.executable, str(root)], check=True
    )
    subprocess.run(
        ["uv", "pip", "install", "--python", str(python), "-e", "."],
        check=True,
    )
    return str(python)


@pytest.mark.network
@pytest.mark.skipif(not HAS_UV, reason="uv is required to install the fixture")
@pytest.mark.parametrize("entry", ["file", "folder", "stdin", "new"])
@pytest.mark.parametrize("backend", ["uv", "pixi"])
def test_editor_sandbox_supplies_server_tools(
    tmp_path: Path, bare_marimo_python: str, entry: str, backend: str
) -> None:
    """Formatting works without adding Ruff to the notebook or host."""
    from websockets.sync.client import connect

    from marimo._environments.uv import find_uv_bin

    if entry == "stdin" and _is_win32():
        pytest.skip("Piped notebooks are not supported on Windows")

    backend_bin = shutil.which(backend)
    if backend_bin is None:
        pytest.skip(f"{backend} is required")
    source = (
        '# /// script\n# dependencies = ["marimo"]\n# ///\n'
        "import marimo\napp = marimo.App()\n"
    )
    notebook = tmp_path / "notebook.py"
    notebook.write_text(
        source.replace('["marimo"]', '["does-not-exist-marimo-test"]')
    )
    targets = {"file": [str(notebook)], "folder": [str(tmp_path)]}
    port = _get_port()
    # A formatter on the test runner's PATH would hide this regression.
    env = {
        **os.environ,
        "UV": str(find_uv_bin()),
        "PATH": os.pathsep.join([str(Path(backend_bin).parent), os.defpath]),
    }
    env.pop("PYTHONPATH", None)
    env.pop("MARIMO_SERVER_OVERLAY", None)
    probe = [
        bare_marimo_python,
        "-c",
        (
            "import importlib.util, shutil; "
            "assert shutil.which('ruff') is None; "
            "assert all(importlib.util.find_spec(p) is None "
            "for p in ('ruff', 'pylsp', 'pylsp_ruff'))"
        ),
    ]
    subprocess.run(probe, env=env, check=True)
    with subprocess.Popen(
        [
            bare_marimo_python,
            "-m",
            "marimo",
            "new" if entry == "new" else "edit",
            *targets.get(entry, []),
            f"--sandbox={backend}",
            "--headless",
            "--no-token",
            "--no-skew-protection",
            "--port",
            str(port),
        ],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as process:
        try:
            assert process.stdin is not None
            if entry == "stdin":
                process.stdin.write(source.encode())
            process.stdin.close()
            assert process.stdout is not None
            output = []
            for line in process.stdout:
                output.append(line.decode())
                if b"URL:" in line:
                    break
            else:
                pytest.fail("Server did not start: " + "".join(output))
            assert _try_fetch(port) is not None
            # An unresolvable manifest must not prevent server startup.
            notebook.write_text(source)
            query = urllib.parse.urlencode(
                {
                    "session_id": "formatting",
                    **({"file": str(notebook)} if entry == "folder" else {}),
                }
            )
            with connect(
                f"ws://{DEFAULT_HOST}:{port}/ws?{query}"
            ) as websocket:
                while True:
                    event = json.loads(websocket.recv(timeout=60))
                    if event["event"] != "marimo":
                        continue
                    message = event["data"]["marimo"]
                    assert message["op"] != "kernel-startup-error", message
                    if message["op"] == "kernel-ready":
                        break
                request = urllib.request.Request(
                    f"http://{DEFAULT_HOST}:{port}/api/kernel/format",
                    data=json.dumps(
                        {
                            "codes": {"cell": "x=  1"},
                            "lineLength": 80,
                        }
                    ).encode(),
                    headers={
                        "Content-Type": "application/json",
                        "Marimo-Session-Id": "formatting",
                    },
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    assert json.load(response) == {"codes": {"cell": "x = 1"}}
        finally:
            process.terminate()
            process.wait(timeout=15)
    assert notebook.read_text() == source
    subprocess.run(probe, env=env, check=True)


@pytest.mark.skipif(
    not (HAS_UV and HAS_ZMQ),
    reason="uv and pyzmq are required for multi-sandbox tests",
)
def test_cli_edit_sandbox_multi_notebook() -> None:
    # With IPC-based kernel, sandbox now works with multi-notebook servers
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "--sandbox",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "home"', contents)
    _check_contents(
        p,
        f'"version": "{get_version()}"'.encode(),
        contents,
    )
    _check_contents(p, b'"serverToken": ', contents)


@pytest.mark.skipif(
    not (HAS_UV and HAS_ZMQ),
    reason="uv and pyzmq are required for multi-sandbox tests",
)
def test_cli_edit_directory_sandbox() -> None:
    # With IPC-based kernel, sandbox now works with directories
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "../",
            "--sandbox",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "home"', contents)
    _check_contents(
        p,
        f'"version": "{get_version()}"'.encode(),
        contents,
    )
    _check_contents(p, b'"serverToken": ', contents)


@pytest.mark.skipif(is_windows(), reason="Windows will prompt for Docker")
def test_cli_edit_by_url() -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "https://github.com/marimo-team/marimo/blob/main/examples/ui/button.py",
            "-p",
            str(port),
            "--headless",
            "--no-token",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)


@pytest.mark.skipif(not HAS_UV, reason="uv is required for sandbox tests")
def test_cli_sandbox_run(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--sandbox",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b"read", contents)


@pytest.mark.skipif(not HAS_UV, reason="uv is required for sandbox tests")
def test_cli_sandbox_run_no_prompt(temp_marimo_file: str) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--no-sandbox",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "read"', contents)


@pytest.mark.skipif(not HAS_UV, reason="uv is required for sandbox tests")
def test_cli_sandbox_run_with_python_version(
    temp_marimo_file_with_inline_metadata: str,
) -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file_with_inline_metadata,
            "-p",
            str(port),
            "--headless",
            "--sandbox",
        ],
        stderr=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    contents = _try_fetch(port)

    # If fetch fails, capture and print server output for debugging
    if contents is None:
        stdout, stderr = p.communicate(timeout=5)
        raise AssertionError(
            f"Server failed to start. stdout:\n{stdout}\nstderr:\n{stderr}"
        )

    _check_contents(p, b"read", contents)

    p.terminate()
    p.wait(timeout=5)


@pytest.mark.xfail(condition=_is_win32(), reason="flaky on Windows")
def test_cli_edit_interrupt_twice() -> None:
    # two SIGINTs should kill the CLI
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ]
    )
    _check_started(port)
    with _patch_signals_win32():
        _interrupt(p)
        assert p.poll() is None
        _interrupt(p)
        # exit code is system dependent when killed by signal
        _check_shutdown(p, check_fn=lambda code: code is not None)


@pytest.mark.xfail(condition=_is_win32(), reason="flaky on Windows")
def test_cli_run_interrupt_twice() -> None:
    # two SIGINTs should kill the CLI
    d = tempfile.TemporaryDirectory()
    path = _temp_run_file(d)
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "run", path, "-p", str(port), "--headless"]
    )
    _check_started(port)
    with _patch_signals_win32():
        _interrupt(p)
        assert p.poll() is None
        _interrupt(p)
        # exit code is system dependent when killed by signal
        _check_shutdown(p, check_fn=lambda code: code is not None)


@pytest.mark.xfail(condition=_is_win32(), reason="flaky on Windows")
def test_cli_edit_shutdown() -> None:
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--skip-update-check",
        ],
        stdin=subprocess.PIPE,
    )
    _check_started(port)
    with _patch_signals_win32():
        _interrupt(p)
        assert p.poll() is None

        assert p.stdin is not None
        _confirm_shutdown(p)
        _check_shutdown(p)


@pytest.mark.xfail(condition=_is_win32(), reason="flaky on Windows")
def test_cli_run_shutdown() -> None:
    d = tempfile.TemporaryDirectory()
    path = _temp_run_file(d)
    port = _get_port()
    p = subprocess.Popen(
        ["marimo", "run", path, "-p", str(port), "--headless", "--no-token"],
        stdin=subprocess.PIPE,
    )
    _check_started(port)
    with _patch_signals_win32():
        _interrupt(p)
        assert p.poll() is None
        assert p.stdin is not None
        p.stdin.write(b"y\n")
        p.stdin.flush()
        time.sleep(3)
        assert p.poll() == 0


def test_cli_edit_sandbox_prompt() -> None:
    port = _get_port()
    path = os.path.join(DIR_PATH, "cli_data", "sandbox.py")
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            path,
            "--headless",
            "--no-token",
            "--skip-update-check",
            "-p",
            str(port),
        ],
        stdin=subprocess.PIPE,
    )
    assert p.poll() is None
    assert p.stdin is not None
    p.stdin.write(b"y\n")
    p.stdin.flush()
    _check_started(port)
    p.kill()


def test_cli_run_sandbox_prompt() -> None:
    port = _get_port()
    path = os.path.join(DIR_PATH, "cli_data", "sandbox.py")
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            path,
            "--headless",
            "--no-token",
            "-p",
            str(port),
        ],
        stdin=subprocess.PIPE,
    )
    assert p.poll() is None
    assert p.stdin is not None
    p.stdin.write(b"y\n")
    p.stdin.flush()
    _check_started(port)
    p.kill()


def test_cli_edit_sandbox_prompt_yes() -> None:
    port = _get_port()
    path = os.path.join(DIR_PATH, "cli_data", "sandbox.py")
    p = subprocess.Popen(
        [
            "marimo",
            "-y",
            "edit",
            path,
            "--headless",
            "--no-token",
            "--skip-update-check",
            "-p",
            str(port),
        ],
    )
    assert p.poll() is None
    _check_started(port)
    p.kill()


def test_cli_run_sandbox_prompt_yes() -> None:
    port = _get_port()
    path = os.path.join(DIR_PATH, "cli_data", "sandbox.py")
    p = subprocess.Popen(
        [
            "marimo",
            "-y",
            "run",
            path,
            "--headless",
            "--no-token",
            "-p",
            str(port),
        ],
    )
    assert p.poll() is None
    _check_started(port)
    p.kill()


@pytest.mark.parametrize(
    "tail_args",
    [
        ["experiment_name=my-exp", "epochs=25"],
        ["--key", "value"],
        ["--key"],
        ["-key", "value"],
    ],
)
def test_cli_run_double_dash_reaches_splitter(tail_args: list[str]) -> None:
    runner = CliRunner()
    captured: dict[str, Any] = {}

    def _capture(
        name: str,
        args: tuple[str, ...],
        args_after_separator: tuple[str, ...] | None = None,
    ) -> tuple[list[str], tuple[str, ...]]:
        captured["name"] = name
        captured["args"] = args
        captured["args_after_separator"] = args_after_separator
        raise click.ClickException("stop after capture")

    with patch(
        "marimo._cli.cli._split_run_paths_and_args", side_effect=_capture
    ):
        result = runner.invoke(
            cli_main,
            ["run", "notebook.py", "--", *tail_args],
        )

    assert result.exit_code != 0
    assert "stop after capture" in result.output
    assert captured["name"] == "notebook.py"
    assert captured["args"] == tuple(tail_args)
    assert captured["args_after_separator"] == tuple(tail_args)


@pytest.mark.parametrize(
    ("args", "args_after_separator", "expected"),
    [
        (
            ("experiment_name=my-exp",),
            ("experiment_name=my-exp",),
            (["notebook.py"], ("experiment_name=my-exp",)),
        ),
        (
            ("other.py", "arg=value"),
            ("arg=value",),
            (["notebook.py", "other.py"], ("arg=value",)),
        ),
        (("other.py",), None, (["notebook.py", "other.py"], ())),
    ],
)
def test_split_run_paths_and_args_with_click_separator_state(
    args: tuple[str, ...],
    args_after_separator: tuple[str, ...] | None,
    expected: tuple[list[str], tuple[str, ...]],
) -> None:
    assert (
        _split_run_paths_and_args("notebook.py", args, args_after_separator)
        == expected
    )


def test_cli_run_double_dash_passes_notebook_argv(tmp_path: Path) -> None:
    runner = CliRunner()
    notebook = tmp_path / "notebook.py"
    notebook.write_text("")

    with (
        patch(
            "marimo._cli.cli.prompt_run_in_container",
            return_value=False,
        ),
        patch("marimo._cli.cli.check_app_correctness"),
        patch("marimo._cli.cli.start") as mock_start,
    ):
        result = runner.invoke(
            cli_main,
            [
                "run",
                str(notebook),
                "--headless",
                "--no-token",
                "--",
                "experiment_name=my-exp",
            ],
        )

    assert result.exit_code == 0, result.output
    mock_start.assert_called_once()
    assert mock_start.call_args.kwargs["argv"] == ["experiment_name=my-exp"]
    assert mock_start.call_args.kwargs["cli_args"] == {}


def test_cli_with_custom_pyproject_config(tmp_path: Path) -> None:
    # Create a custom pyproject.toml with special marimo config
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_content = """
    [tool.marimo]
    formatting = {line_length = 111}

    [tool.marimo.runtime]
    auto_instantiate = false

    [tool.marimo.package_management]
    manager = "pip"
    """
    pyproject_path.write_text(pyproject_content)

    marimo_file = tmp_path / "tmp.py"

    runner = CliRunner()

    with (
        patch(
            "marimo._cli.cli.prompt_run_in_container",
            return_value=False,
        ),
        patch(
            "marimo._utils.platform.check_shared_memory_available",
            return_value=(True, None),
        ),
        patch("marimo._cli.cli.start"),
    ):
        result = runner.invoke(
            cli_main,
            ["edit", str(marimo_file), "--headless", "--no-token"],
        )

    assert result.exit_code == 0, result.output

    # Verify that the custom config from pyproject.toml is loaded
    config_manager = get_default_config_manager(current_path=str(marimo_file))
    config = config_manager.get_config()
    assert config.formatting.line_length == 111
    assert config.runtime.auto_instantiate is False
    assert config.package_management.manager == "pip"


# Test sandbox with config for vscode compatibility
@pytest.mark.skipif(
    not (HAS_UV and HAS_ZMQ),
    reason="uv and pyzmq are required for multi-sandbox tests",
)
def test_cli_with_custom_pyproject_config_no_file(tmp_path: Path) -> None:
    # Create a custom pyproject.toml with special marimo config
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_content = """
    [tool.marimo]
    formatting = {line_length = 111}

    [tool.marimo.runtime]
    auto_instantiate = false

    [tool.marimo.package_management]
    manager = "pip"
    """
    pyproject_path.write_text(pyproject_content)

    def assert_custom_config(contents: bytes | None) -> None:
        assert contents is not None
        # Verify that the custom config is applied
        assert b'"line_length": 111' in contents
        assert b'"auto_instantiate": false' in contents
        # Verify that the package manager is switch to uv because we are running in a sandbox
        # TODO: fix this, it does not get overridden in tests (maybe it is using a different marimo version that the one in CI)
        # assert b'"manager": "uv"' in contents

    # marimo edit --sandbox, in the directory with pyproject.toml
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "--sandbox",
            "-p",
            str(port),
            "--headless",
            "--no-token",
        ],
        cwd=tmp_path,
    )

    try:
        contents = _try_fetch(port)
        assert_custom_config(contents)
    finally:
        p.kill()

    # The unnamed editor reads the same project configuration.
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "new",
            "--sandbox",
            "-p",
            str(port),
            "--headless",
            "--no-token",
        ],
        cwd=tmp_path,
    )
    try:
        assert_custom_config(_try_fetch(port))
    finally:
        p.kill()
        p.wait()


# shell-completion has 1 input (value of $SHELL) & 3 outputs (return code, stdout, & stderr)
# parameterize to give coverage. We use a boolean to specify if output on that stream should be present.
@pytest.mark.parametrize(
    ("shell", "rc", "expect_stdout", "expect_stderr"),
    [
        # valid shell values, rc of 0, data only on stdout
        ("bash", 0, True, False),
        ("bash.exe", 0, True, False),
        ("/usr/bin/zsh", 0, True, False),
        pytest.param(
            r"c:\spam\eggs\fish.exe",
            0,
            True,
            False,
            marks=pytest.mark.skipif(
                not sys.platform.startswith(("win32", "cygwin")),
                reason="win32 only",
            ),
        ),
        # invalid shell values, rc of 1, data only on stderr
        ("bogus", 1, False, True),
        ("", 1, False, True),
    ],
)
def test_shell_completion(
    shell: str, rc: int, expect_stdout: bool, expect_stderr: bool
) -> None:
    test_env = os.environ.copy()
    test_env["SHELL"] = shell
    p = subprocess.run(
        ["marimo", "shell-completion"],
        capture_output=True,
        env=test_env,
    )
    assert p.returncode == rc
    assert bool(len(p.stdout)) == expect_stdout
    assert bool(len(p.stderr)) == expect_stderr


HAS_DOCKER = DependencyManager.which("docker")


@pytest.mark.parametrize("mode", ["edit", "run"])
@pytest.mark.parametrize("startup_fails", [False, True])
def test_cli_stages_only_the_local_notebook(
    mode: str,
    startup_fails: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(tmp_path)
    project = Path("project with spaces")
    project.mkdir()
    source = project / "local notebook.py"
    source.write_text("original source", encoding="utf-8")
    (project / "adjacent.txt").write_text("adjacent file", encoding="utf-8")
    staged: list[Path] = []

    def start(request: LaunchRequest) -> StartFailure | Mock:
        (mount,) = request.mounts
        staging = Path(mount.source)
        staged.append(staging)
        assert staging.parent == home
        assert {path.name for path in staging.iterdir()} == {source.name}
        assert not mount.read_only
        assert request.argv[-1] == f"{mount.target}/{source.name}"
        assert request.working_directory == mount.target
        copy = staging / source.name
        assert copy.read_text(encoding="utf-8") == "original source"
        copy.write_text("changed copy", encoding="utf-8")
        if startup_fails:
            return StartFailure(
                EngineFailure("Docker", "start", "test failure")
            )
        session = Mock()
        session.identity = ContainerIdentity("Docker", "owned")
        session.logs.return_value = iter(())
        session.exit_result.return_value = WorkloadExit(0)
        session.close.return_value = CleanupComplete("removed")
        return session

    with patch("marimo._cli.containers.launcher.resolve_engine") as resolve:
        resolve.return_value.start.side_effect = start
        result = CliRunner().invoke(
            cli_main, [mode, str(source), "--untrusted"]
        )

    assert result.exit_code == int(startup_fails), result.exception
    (staging,) = staged
    assert not staging.exists()
    assert source.read_text(encoding="utf-8") == "original source"
    assert ("save and download" in result.output.lower()) == (mode == "edit")


@pytest.mark.parametrize("mode", ["edit", "run"])
@pytest.mark.parametrize("form", ["directory", "missing", "multiple", "html"])
def test_cli_rejects_unsupported_container_inputs_before_host_execution(
    mode: str, form: str, tmp_path: Path
) -> None:
    source = tmp_path / "notebook.py"
    source.touch()
    html = tmp_path / "regular.html"
    html.write_text("<html>Not a notebook</html>", encoding="utf-8")
    paths = {
        "directory": [str(tmp_path)],
        "missing": [str(tmp_path / "missing.py")],
        "multiple": [str(source), str(source)],
        "html": [str(html)],
    }[form]
    with (
        patch("marimo._cli.cli.validate_name") as validate_host,
        patch("marimo._cli.containers.launcher.resolve_engine") as resolve,
    ):
        result = CliRunner().invoke(cli_main, [mode, "--untrusted", *paths])
    assert result.exit_code == 2, result.output
    assert "notebook" in result.output
    validate_host.assert_not_called()
    resolve.assert_not_called()


@pytest.mark.parametrize("mode", ["edit", "run"])
@pytest.mark.parametrize(
    ("option", "expected"),
    [
        ([], "docker"),
        (["--container-engine", " podman "], "podman"),
        (["--container-engine", "nerdctl"], "nerdctl"),
        (["--container-engine", "container"], "container"),
        (
            ["--container-engine", "/path to engine/finch"],
            "/path to engine/finch",
        ),
        (["--container-engine", "custom-engine"], "custom-engine"),
    ],
)
def test_cli_forwards_container_engine(
    mode: str, option: list[str], expected: str
) -> None:
    with patch("marimo._cli.cli.run_in_container") as launch:
        result = CliRunner().invoke(
            cli_main,
            [
                mode,
                "https://example.com/notebook.py",
                "--untrusted",
                *option,
                "--port",
                "9123",
            ],
        )

    assert result.exit_code == 0, result.output
    launch.assert_called_once()
    assert launch.call_args.kwargs["container_engine"] == expected
    assert launch.call_args.kwargs["port"] == 9123


@pytest.mark.parametrize("mode", ["edit", "run"])
def test_cli_rejects_empty_container_engine(mode: str) -> None:
    result = CliRunner().invoke(
        cli_main,
        [
            mode,
            "https://example.com/notebook.py",
            "--untrusted",
            "--container-engine",
            "  ",
        ],
    )
    assert result.exit_code == 2
    assert "Must not be empty" in result.output


def test_cli_does_not_fall_back_when_container_engine_is_missing(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "missing engine"
    result = CliRunner().invoke(
        cli_main,
        [
            "run",
            "https://example.com/notebook.py",
            "--untrusted",
            "--container-engine",
            str(executable),
        ],
    )
    assert result.exit_code == 1
    assert str(executable) in result.output
    assert "availability check failed" in result.output


@pytest.mark.parametrize("mode", ["edit", "run"])
def test_cli_container_startup_reports_engine_error(mode: str) -> None:
    with patch("subprocess.run") as run:

        def docker_command(
            args: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if args[:2] in (["docker", "run"], ["docker", "create"]):
                raise subprocess.CalledProcessError(
                    125, args, stderr="image pull denied"
                )
            return subprocess.CompletedProcess(args, 0, "", "")

        run.side_effect = docker_command
        result = CliRunner().invoke(
            cli_main, [mode, "https://example.com/notebook.py", "--untrusted"]
        )

    assert result.exit_code == 1
    assert "image pull denied" in result.output
    assert "Container removed." not in result.output
    assert "Container is already absent." not in result.output


@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(1, "info", stderr="Service unavailable"),
        subprocess.TimeoutExpired("info", 10),
        PermissionError("Permission denied"),
    ],
)
def test_cli_container_reports_failed_engine_availability(
    error: Exception,
) -> None:
    with patch("subprocess.run", side_effect=error) as run:
        result = CliRunner().invoke(
            cli_main,
            [
                "edit",
                "https://example.com/notebook.py",
                "--untrusted",
                "--container-engine",
                "podman",
            ],
        )

    assert result.exit_code == 1, result.output
    assert "Podman availability check failed" in result.output
    run.assert_called_once()
    assert run.call_args.args[0] == ["podman", "info"]
    assert run.call_args.kwargs["timeout"] == 10


@pytest.mark.parametrize("status", [0, 7])
def test_cli_container_reports_cleanup_failure(status: int) -> None:
    session = Mock()
    session.identity = ContainerIdentity("Docker", "owned")
    session.logs.return_value = iter(["final output\n"])
    session.exit_result.return_value = WorkloadExit(status)
    session.close.return_value = EngineFailure(
        "Docker", "remove", "permission denied", "owned"
    )
    with patch("marimo._cli.containers.launcher.resolve_engine") as resolve:
        resolve.return_value.start.return_value = session
        result = CliRunner().invoke(
            cli_main, ["run", "https://example.com/notebook.py", "--untrusted"]
        )

    assert result.exit_code == 1
    assert "final output" in result.output
    assert (
        "Docker remove failed for container owned: permission denied"
        in result.output
    )
    if status:
        assert result.output.index(
            "Notebook exited with status 7"
        ) < result.output.index("permission denied")
    session.close.assert_called_once()


def test_cli_container_closes_session_on_interrupt() -> None:
    session = Mock()
    session.identity = ContainerIdentity("Docker", "owned")
    session.logs.side_effect = KeyboardInterrupt
    session.close.return_value = CleanupComplete("removed")
    with patch("marimo._cli.containers.launcher.resolve_engine") as resolve:
        resolve.return_value.start.return_value = session
        result = CliRunner().invoke(
            cli_main,
            ["edit", "https://example.com/notebook.py", "--untrusted"],
        )

    assert result.exit_code == 0
    assert "Received keyboard interrupt." in result.output
    assert "Container removed." in result.output
    session.close.assert_called_once()


@pytest.mark.parametrize("backend", ["uv", "pixi"])
def test_cli_edit_remote_sandbox_names_container_engine_once(
    backend: str, temp_marimo_file: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from marimo._config.settings import GLOBAL_SETTINGS

    args = [
        "edit",
        "https://example.com/notebook.py",
        f"--sandbox={backend}",
        "--container-engine",
        "finch",
        "--headless",
        "--skip-update-check",
    ]
    monkeypatch.setattr(sys, "argv", ["marimo", *args])
    monkeypatch.delenv("MARIMO_SERVER_OVERLAY", raising=False)
    monkeypatch.delenv("MARIMO_MANAGE_SCRIPT_METADATA", raising=False)
    monkeypatch.setattr(GLOBAL_SETTINGS, "IN_SECURE_ENVIRONMENT", False)
    monkeypatch.setattr(GLOBAL_SETTINGS, "MANAGE_SCRIPT_METADATA", False)

    with (
        patch("marimo._cli.containers.launcher.sys") as terminal,
        patch(
            "marimo._cli.containers.launcher.click.confirm", return_value=False
        ) as confirm,
        patch(
            "marimo._cli.cli.validate_name",
            return_value=(temp_marimo_file, None),
        ),
        patch("marimo._cli.sandbox.require_sandbox_backend"),
        patch(
            "marimo._environments.backends._uv_launcher",
            return_value=(backend,),
        ),
        patch("marimo._cli.sandbox._wait_on_plan", return_value=0) as wait,
        patch(
            "marimo._utils.platform.check_shared_memory_available",
            return_value=(True, None),
        ),
        patch("marimo._cli.cli.start") as start_server,
    ):
        terminal.stdin.isatty.return_value = True
        runner = CliRunner()
        outer = runner.invoke(cli_main, args)
        assert outer.exit_code == 0, outer.output
        confirm.assert_called_once()
        assert "using finch" in confirm.call_args.args[0]
        start_server.assert_not_called()

        plan = wait.call_args.args[0]
        child_args = list(plan.argv[plan.argv.index("-m") + 2 :])
        with patch.dict(os.environ, plan.env):
            # CliRunner reuses the interpreter; refresh the setting that a
            # child process would initialize from its environment at import.
            monkeypatch.setattr(
                GLOBAL_SETTINGS,
                "MANAGE_SCRIPT_METADATA",
                is_env_true("MARIMO_MANAGE_SCRIPT_METADATA"),
            )
            inner = runner.invoke(cli_main, child_args)
        assert inner.exit_code == 0, inner.output
        confirm.assert_called_once()
        wait.assert_called_once()
        start_server.assert_called_once()
        assert start_server.call_args.kwargs["sandbox"] == backend


@pytest.mark.skipif(
    HAS_DOCKER, reason="docker is required to be not installed"
)
def test_cli_run_container_remote_url():
    remote_url = "https://example.com/notebook.py"
    p = subprocess.Popen(
        [
            "marimo",
            "-y",
            "edit",
            remote_url,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    # Should fail with missing docker
    stdout, stderr = p.communicate(timeout=5)
    assert p.returncode != 0
    output = stdout.decode() + stderr.decode()
    assert "Docker is not installed" in output


def test_cli_edit_trusted(temp_marimo_file: str) -> None:
    # --trusted should work normally with local files
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--no-token",
            "--trusted",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "edit"', contents)


@pytest.mark.skipif(
    HAS_DOCKER, reason="docker is required to be not installed"
)
def test_cli_edit_no_trusted(temp_marimo_file: str) -> None:
    # --untrusted should try to use Docker, fail if not installed
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            temp_marimo_file,
            "--untrusted",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    # Should fail with missing docker
    stdout, stderr = p.communicate(timeout=5)
    assert p.returncode != 0
    output = stdout.decode() + stderr.decode()
    assert "Docker is not installed" in output


def test_cli_run_trusted(temp_marimo_file: str) -> None:
    # --trusted should work normally with local files
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file,
            "-p",
            str(port),
            "--headless",
            "--trusted",
        ]
    )
    contents = _try_fetch(port)
    _check_contents(p, b'"mode": "read"', contents)


@pytest.mark.skipif(
    HAS_DOCKER, reason="docker is required to be not installed"
)
def test_cli_run_no_trusted(temp_marimo_file: str) -> None:
    # --untrusted should try to use Docker, fail if not installed
    p = subprocess.Popen(
        [
            "marimo",
            "run",
            temp_marimo_file,
            "--untrusted",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    # Should fail with missing docker
    stdout, stderr = p.communicate(timeout=5)
    assert p.returncode != 0
    output = stdout.decode() + stderr.decode()
    assert "Docker is not installed" in output


def test_cli_edit_with_convert(
    temp_possible_file: str,
) -> None:
    # Convert should be able to handle anything.
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "-y",
            "edit",
            "--convert",
            temp_possible_file,
            "--port",
            str(port),
            "--no-token",
            "--headless",
        ],
        stderr=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    contents = _try_fetch(port)

    # If fetch fails, capture and print server output for debugging
    if contents is None:
        stdout, stderr = p.communicate(timeout=5)
        raise AssertionError(
            f"Server failed to start. stdout:\n{stdout}\nstderr:\n{stderr}"
        )

    _check_contents(p, b"read", contents)

    p.terminate()
    p.wait(timeout=5)


def test_cli_edit_with_timeout() -> None:
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "--no-token",
            "--headless",
            "--timeout",
            "0.01",  # very short timeout
        ],
        stderr=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    stdout, _ = p.communicate(timeout=5)
    assert "Timeout due to inactivity" in stdout


def test_cli_edit_with_session_ttl() -> None:
    """Test that --session-ttl option is accepted by edit command."""
    port = _get_port()
    p = subprocess.Popen(
        [
            "marimo",
            "edit",
            "--no-token",
            "--headless",
            "-p",
            str(port),
            "--session-ttl",
            "300",
            "--skip-update-check",
        ],
        stderr=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        contents = _try_fetch(port)
        _check_contents(p, b'"mode": "home"', contents)
    finally:
        p.kill()
        p.wait(timeout=5)


@pytest.mark.parametrize("bad_port", ["-1", "65536", "70000"])
@pytest.mark.parametrize(
    "cmd",
    [
        ["edit"],
        ["run"],
        ["new"],
        ["tutorial", "intro"],
    ],
)
def test_cli_port_out_of_range(cmd: list[str], bad_port: str) -> None:
    runner = CliRunner()
    result = runner.invoke(cli_main, [*cmd, "--port", bad_port])
    assert result.exit_code == 2
    assert "not in the range 0<=x<=65535" in result.output


@pytest.mark.parametrize("bad_port", ["-1", "65536"])
def test_cli_development_preview_port_out_of_range(
    tmp_path: Path, bad_port: str
) -> None:
    nb = tmp_path / "app.py"
    nb.write_text("")
    runner = CliRunner()
    result = runner.invoke(
        cli_main, ["development", "preview", str(nb), "--port", bad_port]
    )
    assert result.exit_code == 2
    assert "not in the range 0<=x<=65535" in result.output
