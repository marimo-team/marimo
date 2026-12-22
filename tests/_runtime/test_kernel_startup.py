# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


def test_kernel_startup_does_not_import_from_notebook_directory(
    tmp_path: Path,
) -> None:
    # A fresh interpreter keeps pytest's already imported modules from
    # masking imports that would resolve locally in a new editor kernel.
    result = subprocess.run(
        [sys.executable, "-P", __file__, str(tmp_path / "app.py")],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    marker = tmp_path / "imported"
    captured = marker.read_text().splitlines() if marker.exists() else []
    assert captured == ["_notebook_import_probe"], (captured, result.stderr)
    assert result.returncode == 0, result.stderr


def test_inherited_notebook_path_during_kernel_startup(tmp_path: Path) -> None:
    # Simulate a new optional dependency imported by a startup handler.
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from marimo._runtime import runtime
        from tests._runtime.test_kernel_startup import _start_kernel

        install = runtime._install_subprocess_handlers
        def install_with_optional_import(*args):
            install(*args)
            try:
                import _optional_startup_plugin
            except ModuleNotFoundError:
                pass

        runtime._install_subprocess_handlers = install_with_optional_import
        notebook = Path(sys.argv[1])
        sys.path.insert(0, str(notebook.parent))
        _start_kernel(notebook)
        """
    )
    result = subprocess.run(
        [sys.executable, "-P", "-c", script, str(tmp_path / "app.py")],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "imported").read_text().splitlines() == [
        "_notebook_import_probe"
    ]


def test_startup_restores_path_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytest

    from marimo._runtime.runtime import _startup_imports

    monkeypatch.chdir(tmp_path)
    paths = ["", str(tmp_path.parent), ".", str(tmp_path), ""]
    monkeypatch.setattr(sys, "path", paths.copy())

    def fail_during_startup() -> None:
        with _startup_imports(str(tmp_path / "app.py")):
            assert sys.path == [str(tmp_path.parent)]
            raise RuntimeError("startup failed")

    with pytest.raises(RuntimeError, match="startup failed"):
        fail_during_startup()
    assert sys.path == paths


def test_startup_excludes_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pytest

    from marimo._runtime.runtime import _startup_imports

    directory = tmp_path / "project"
    directory.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(directory, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks is not supported")
    monkeypatch.setattr(sys, "path", [str(alias), str(tmp_path)])
    with _startup_imports(str(directory / "app.py")):
        assert sys.path == [str(tmp_path)]
    assert sys.path == [str(alias), str(tmp_path)]


def _start_kernel(notebook: Path) -> None:
    from importlib import import_module
    from importlib.abc import PathEntryFinder
    from importlib.util import spec_from_file_location
    from queue import Queue

    from marimo._config.config import DEFAULT_CONFIG
    from marimo._runtime.commands import StopKernelCommand
    from marimo._runtime.runtime import launch_kernel
    from tests._runtime._helpers.factories import default_app_metadata

    # Offer a local file for every module name. Record execution separately
    # from availability checks such as importlib.util.find_spec().
    notebook.write_text(
        "from pathlib import Path\n"
        'with Path(__file__).with_name("imported").open("a") as log:\n'
        "    print(__name__, file=log)\n"
    )

    class NotebookFinder(PathEntryFinder):
        def find_spec(self, fullname: str, target=None):
            del target
            return spec_from_file_location(fullname, notebook)

    class ControlQueue(Queue):
        def get(self, block=True, timeout=None):
            command = super().get(block, timeout)
            if isinstance(command, StopKernelCommand):
                # At the first command, prove local imports are available
                # and the recorder really observes them.
                import_module("_notebook_import_probe")
            return command

    sys.path_importer_cache[str(notebook.parent)] = NotebookFinder()
    control = ControlQueue()
    control.put(StopKernelCommand())
    launch_kernel(
        control_queue=control,
        set_ui_element_queue=Queue(),
        completion_queue=Queue(),
        input_queue=Queue(),
        stream_queue=Queue(),
        stream_target=None,
        is_edit_mode=True,
        configs={},
        app_metadata=default_app_metadata(filename=str(notebook)),
        user_config=DEFAULT_CONFIG,
        virtual_file_storage=None,
        redirect_console_to_browser=False,
    )
    assert control.empty(), "Kernel never reached the control loop"


if __name__ == "__main__":
    _start_kernel(Path(sys.argv[1]))
