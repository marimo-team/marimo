# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
from typing import NotRequired

if sys.version_info >= (3, 12):
    from typing import TypedDict, override
else:
    from typing_extensions import TypedDict, override

__all__ = ["NotRequired", "TypedDict", "override"]
