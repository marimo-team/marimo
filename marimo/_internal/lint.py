# Copyright 2026 Marimo. All rights reserved.
"""Internal API for linting marimo notebooks."""

from marimo._lint import check_file
from marimo._lint.formatters import IssueJSON

__all__ = [
    "IssueJSON",
    "check_file",
]
