# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from marimo._utils.url import is_url


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8/macros.tex",
        "http://127.0.0.1:80/macros.tex",
        "http://127.0.0.1:8000/macros.tex",
        "http://127.0.0.1:65535/macros.tex",
    ],
)
def test_is_url_accepts_valid_ports(url: str) -> None:
    assert is_url(url)


def test_url_pattern_compiled_on_first_use_only() -> None:
    # Subprocess, because this test module has already imported `url`.
    script = textwrap.dedent(
        """
        import re
        import sys

        compiled = []
        original_compile = re.compile

        def counting_compile(pattern, flags=0):
            if isinstance(pattern, str) and "private_ip" in pattern:
                compiled.append(pattern)
            return original_compile(pattern, flags)

        re.compile = counting_compile

        sys.path.insert(0, sys.argv[1])
        from marimo._utils.url import is_url

        assert compiled == [], "URL pattern compiled at import"
        assert is_url("https://marimo.io")
        assert not is_url("not a url")
        assert len(compiled) == 1, len(compiled)
        """
    )
    repo_root = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "-EP", "-c", script, str(repo_root)], check=True
    )
