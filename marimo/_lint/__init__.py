# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from marimo._lint.diagnostic import Diagnostic, Severity
from marimo._lint.formatters import IssueJSON
from marimo._lint.linter import FileStatus, Linter
from marimo._lint.rule_engine import EarlyStoppingConfig, RuleEngine
from marimo._lint.rules.base import LintRule
from marimo._utils.files import async_expand_file_patterns

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._ast.type_inference import TypeInferenceMode
    from marimo._config.config_schema import LintConfig


# Define severity ordering (lower index = higher priority)
SEVERITY_ORDER = {
    Severity.BREAKING: 0,
    Severity.RUNTIME: 1,
    Severity.FORMATTING: 2,
    Severity.WASM: 3,
}


def resolve_lint_config(
    select_rules: str | tuple[str, ...] | None,
    ignore_rules: str | None,
) -> LintConfig | None:
    """Resolve lint config from config files and rule overrides."""
    import os

    from marimo._config.manager import get_default_config_manager

    config_mgr = get_default_config_manager(current_path=os.getcwd())
    full_config = config_mgr.get_config(hide_secrets=False)
    lint_config = full_config.lint

    if isinstance(select_rules, str):
        select_rules = tuple(select_rules.split(","))
    if select_rules is not None:
        lint_config.select = [s.strip() for s in select_rules if s.strip()]

    # CLI --ignore appends to config ignore
    if ignore_rules is not None:
        parsed = [s.strip() for s in ignore_rules.split(",") if s.strip()]
        existing = list(lint_config.ignore)
        lint_config.ignore = existing + parsed

    return lint_config if lint_config.to_dict() else None


async def check_file(
    path: str | Path,
    *,
    select_rules: tuple[str, ...] | None = None,
) -> list[IssueJSON]:
    """Check one notebook path without applying fixes.

    Pass rule codes or prefixes to override the configured selection.
    For example, `select_rules=("MB",)` selects the breaking rules.
    Configured ignores and inline notebook settings apply just as they
    do for `marimo check`.

    Returns the `issues` from `marimo check --format json`, including file
    errors. Clean and skipped files both return an empty list.
    """
    linter = Linter(
        formatter="json",
        lint_config=resolve_lint_config(select_rules, ignore_rules=None),
    )
    await linter._run_streaming_async(iter([Path(path)]))
    return linter.get_json_result()["issues"]


def run_check(
    file_patterns: tuple[str, ...],
    pipe: Callable[[str], None] | None = None,
    fix: bool = False,
    unsafe_fixes: bool = False,
    ignore_scripts: bool = False,
    formatter: str = "full",
    lint_config: LintConfig | None = None,
    infer_types: TypeInferenceMode | None = "off",
    line_length: int | None = 79,
) -> Linter:
    """Run linting checks on files matching patterns (CLI entry point).

    High-level interface that handles file discovery, parsing, and aggregation.
    Used by the `marimo check` command.

    Args:
        file_patterns: Glob patterns for file discovery
        pipe: Optional function to call for streaming output
        fix: Whether to fix files automatically
        unsafe_fixes: Whether to enable unsafe fixes that may change behavior
        ignore_scripts: Whether to ignore files not recognizable as marimo notebooks
        formatter: Output format for diagnostics ("full" or "json")
        lint_config: Optional lint rule selection config
        infer_types: Inference backend, or None to use notebook configuration.
        line_length: Parameter line width, or None to use notebook configuration.

    Returns:
        Linter with per-file status and diagnostics
    """
    # Get async generator for files
    files_to_check = async_expand_file_patterns(file_patterns)

    linter = Linter(
        pipe=pipe,
        fix_files=fix,
        unsafe_fixes=unsafe_fixes,
        ignore_scripts=ignore_scripts,
        formatter=formatter,
        lint_config=lint_config,
        infer_types=infer_types,
        line_length=line_length,
    )
    linter.run_streaming(files_to_check)
    return linter


def collect_messages(
    file_patterns: str | tuple[str, ...],
    min_severity: Severity = Severity.BREAKING,
) -> tuple[Linter, str]:
    """Run linting checks and collect all messages as a string.

    Simple interface for collecting linting messages without streaming output.
    Used when you need to capture all linting output for error reporting.
    Never performs fixes - only collects messages.

    Args:
        file_patterns: File pattern(s) for file discovery
        min_severity: Minimum severity level to include (defaults to BREAKING)

    Returns:
        Tuple of (Linter with per-file status and diagnostics, collected messages)
    """
    messages = []

    def message_pipe(msg: str) -> None:
        messages.append(msg)

    # Normalize to tuple
    if isinstance(file_patterns, str):
        file_patterns = (file_patterns,)

    # Create filtered rules based on severity
    from marimo._lint.rules import RULE_CODES

    min_severity_level = SEVERITY_ORDER[min_severity]
    filtered_rules = [
        rule()
        for rule in RULE_CODES.values()
        if SEVERITY_ORDER[rule().severity] <= min_severity_level
    ]

    # Create linter with filtered rules
    linter = Linter(
        pipe=message_pipe,
        fix_files=False,
        unsafe_fixes=False,
        rules=filtered_rules,
    )

    files_to_check = async_expand_file_patterns(file_patterns)
    linter.run_streaming(files_to_check)

    return linter, "\n".join(messages)


__all__ = [
    "Diagnostic",
    "EarlyStoppingConfig",
    "FileStatus",
    "LintRule",
    "Linter",
    "RuleEngine",
    "Severity",
    "check_file",
    "collect_messages",
    "resolve_lint_config",
    "run_check",
]
