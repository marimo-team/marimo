# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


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
