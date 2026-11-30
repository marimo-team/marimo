# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import math

import pytest

from tests.utils import assert_call_counts


def test_call_counts_run_real_functions_and_restore_patches() -> None:
    original = math.sqrt
    with assert_call_counts({"math.sqrt": 1}):
        assert math.sqrt(9) == 3
    assert math.sqrt is original

    with pytest.raises(AssertionError):
        with assert_call_counts({"math.sqrt": 0}):
            math.sqrt(9)
    assert math.sqrt is original

    with pytest.raises(ValueError, match="math domain error"):
        with assert_call_counts({"math.sqrt": 1}):
            math.sqrt(-1)
    assert math.sqrt is original
