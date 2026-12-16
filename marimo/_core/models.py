# Copyright 2026 Marimo. All rights reserved.
"""Widget model state on the notebook stream."""

from __future__ import annotations

from copy import deepcopy

import msgspec
from msgspec.structs import replace

from marimo._core import protocol


def _same_value(left: protocol.JsonValue, right: protocol.JsonValue) -> bool:
    # Python equates True and 1, even inside lists and dictionaries.
    return msgspec.json.encode(
        left, order="deterministic"
    ) == msgspec.json.encode(right, order="deterministic")


def apply_patch(
    model: protocol.Model, patch: protocol.ModelPatch
) -> tuple[protocol.Model, protocol.ModelPatch] | None:
    """Return the new snapshot record and only the fields that changed."""
    changed = {
        key: value
        for key, value in patch.state.items()
        if key not in model.state or not _same_value(model.state[key], value)
    }
    if not changed:
        return None
    state = deepcopy(changed)
    return replace(model, state=model.state | state), replace(
        patch, state=state
    )
