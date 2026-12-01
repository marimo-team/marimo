from __future__ import annotations

import subprocess
import sys

from tests.mocks import snapshotter
from tests.utils import explore_module

snapshot = snapshotter(__file__)


def test_api():
    import marimo as mo

    results = explore_module(mo)
    assert len(results) > 0
    snapshot("api.txt", "\n".join(results))


def test_import_marimo_does_not_load_lint() -> None:
    code = (
        "import sys, marimo\n"
        "assert 'marimo._runtime.runtime' in sys.modules\n"
        "print(sorted(m for m in sys.modules if m.startswith('marimo._lint')))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "[]"
