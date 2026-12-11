# Copyright 2026 Marimo. All rights reserved.
import subprocess
import sys
from textwrap import dedent


def test_import_linter_without_entropy() -> None:
    script = dedent(
        """\
        # Let the standard library initialize its own RNG and process authkey.
        import multiprocessing
        import os
        import random

        seed = random.Random.seed

        def reject_entropy(*args):
            raise AssertionError("Entropy requested during linter import")

        def reject_unseeded_random(self, a=None, version=2):
            if a is None:
                reject_entropy()
            seed(self, a, version)

        os.urandom = random._urandom = reject_entropy
        random.Random.seed = reject_unseeded_random

        from marimo._lint import Linter, resolve_lint_config
        """
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=30)
