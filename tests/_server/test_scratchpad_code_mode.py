# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from textwrap import dedent
from typing import TYPE_CHECKING
from unittest.mock import patch

from marimo._runtime.commands import ExecuteScratchpadCommand
from marimo._server.scratchpad import ScratchCellListener, run_scratchpad_code
from tests._server.host.live import open_host
from tests._server.test_scratchpad import _build_request

if TYPE_CHECKING:
    from pathlib import Path


async def test_editor_does_not_replace_code_mode_result_or_stdout(
    tmp_path: Path,
) -> None:
    code = dedent("""
        import os
        import sys
        import threading

        worker = threading.Thread(target=print, args=("from worker",))
        worker.start()
        worker.join()
        _ = os.write(sys.stdout.fileno(), b"from native\\n")
        42
        """)
    source = "import marimo\napp = marimo.App()\n"
    async with open_host(tmp_path, source) as (app, notebook_id, _):
        bridge = app.state.host_context.bridge
        session = bridge.session_for_notebook(notebook_id)
        assert session is not None
        wait = ScratchCellListener.wait

        async def wait_for_both(
            listener: ScratchCellListener, timeout: float
        ) -> None:
            await wait(listener, timeout)
            # Replace the shared scratch cell before the sidebar reads its result.
            editor = ScratchCellListener(run_id="editor")
            with session.scoped(editor):
                session.put_control_request(
                    ExecuteScratchpadCommand(
                        code="print('editor')\n222", run_id="editor"
                    ),
                    from_consumer_id=None,
                )
                await wait(editor, timeout=5)
            assert editor.result is not None
            assert "".join(editor.result.stdout) == "editor\n"

        with patch.object(ScratchCellListener, "wait", wait_for_both):
            result = await run_scratchpad_code(
                session,
                _build_request(),
                code=code,
                server_url="http://localhost:1234",
                auth_token="test-token",
            )

    assert result.success, result
    assert result.output == "<pre class='text-xs'>42</pre>"
    assert sorted("".join(result.stdout).splitlines()) == [
        "from native",
        "from worker",
    ]
