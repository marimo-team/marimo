# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from marimo._ast.load import get_notebook_status
from marimo._ast.parse import MarimoFileError
from marimo._cli.print import red
from marimo._config.manager import get_default_config_manager
from marimo._convert.converters import MarimoConvert
from marimo._lint.diagnostic import Diagnostic, Severity
from marimo._lint.formatters import LintResultJSON
from marimo._lint.rule_engine import EarlyStoppingConfig, RuleEngine
from marimo._loggers import capture_output
from marimo._schemas.serialization import NotebookSerialization
from marimo._utils import async_path
from marimo._utils.generated_with import (
    contents_differ_excluding_generated_with,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

    from marimo._ast.type_inference import TypeInferenceMode
    from marimo._config.config_schema import LintConfig
    from marimo._lint.rules.base import LintRule


async def _to_async_iterator(
    files_to_check: AsyncIterator[Path] | Iterator[Path],
) -> AsyncIterator[Path]:
    """Convert a regular iterator to an async iterator if needed."""
    if hasattr(files_to_check, "__aiter__"):
        # Already an async iterator
        async for file_path in files_to_check:
            yield file_path
    else:
        # Convert regular iterator to async
        for file_path in files_to_check:
            yield file_path


@dataclass
class FileStatus:
    """Processing status and results for a single file."""

    file: str  # File path
    diagnostics: list[Diagnostic] = field(
        default_factory=list
    )  # Found diagnostics
    skipped: bool = False  # File skipped (not a notebook)
    failed: bool = False  # Parsing/processing failed
    message: str = ""  # Status message
    details: list[str] = field(default_factory=list)  # Error details
    notebook: NotebookSerialization | None = None
    contents: str | None = None  # Store original file contents


class Linter:
    """High-level interface for linting and fixing marimo files.

    Orchestrates file-level processing and delegates notebook linting to RuleEngine.
    """

    def __init__(
        self,
        early_stopping: EarlyStoppingConfig | None = None,
        pipe: Callable[[str], None] | None = None,
        fix_files: bool = False,
        unsafe_fixes: bool = False,
        rules: list[LintRule] | None = None,
        ignore_scripts: bool = False,
        formatter: str = "full",
        lint_config: LintConfig | None = None,
        infer_types: TypeInferenceMode | None = "off",
        line_length: int | None = 79,
    ):
        if rules is not None:
            self.rule_engine = RuleEngine(rules, early_stopping)
        else:
            self.rule_engine = RuleEngine.create_default(
                early_stopping, lint_config=lint_config
            )
        self.pipe = pipe
        self.fix_files = fix_files
        self.unsafe_fixes = unsafe_fixes
        self.ignore_scripts = ignore_scripts
        self.formatter = formatter
        # None inherits notebook configuration, while "off" overrides it.
        self.infer_types = infer_types
        self.line_length = line_length
        self.files: list[FileStatus] = []
        self._lint_config = lint_config
        self._early_stopping = early_stopping
        self._explicit_rules = rules is not None

        # Create rule lookup for unsafe fixes
        self.rule_lookup = {rule.code: rule for rule in self.rule_engine.rules}

        # File processing state
        self.errored: bool = False

        # Counters for summary
        self.fixed_count: int = 0
        self.issues_count: int = 0

    def _rule_engine_for_file(
        self, file_path: str, notebook: NotebookSerialization
    ) -> RuleEngine:
        """Return a RuleEngine for the given file.

        When notebook metadata specifies lint settings and no explicit rules
        were provided, merge those settings with the global lint config.
        """
        if self._explicit_rules:
            return self.rule_engine

        from marimo._config.notebook import read_notebook_config

        try:
            file_config = read_notebook_config(
                notebook.header.value if notebook.header else "",
                markdown=file_path.endswith((".md", ".qmd")),
                location=file_path,
            )
        except Exception:
            return self.rule_engine

        file_lint = file_config.get("lint")
        if not file_lint:
            return self.rule_engine

        # Merge: file-level config is additive to the global config
        from marimo._config.config_schema import LintConfig

        merged = (
            LintConfig.from_dict(self._lint_config.to_dict())
            if self._lint_config
            else LintConfig()
        )
        if "select" in file_lint:
            existing = list(merged.select)
            merged.select = existing + file_lint["select"]
        if "ignore" in file_lint:
            existing = list(merged.ignore)
            merged.ignore = existing + file_lint["ignore"]

        return RuleEngine.create_default(
            self._early_stopping, lint_config=merged
        )

    async def _process_single_file(self, file: Path) -> FileStatus:
        """Process a single file and return its status."""
        file_path = str(file)
        file_status = FileStatus(file=file_path)
        # Check if file exists first
        if not await async_path.exists(file):
            self.errored = True
            file_status.failed = True
            file_status.message = f"File not found: {file_path}"
            file_status.details = [
                f"FileNotFoundError: No such file or directory: '{file_path}'"
            ]
            return file_status

        # Check if file is a supported notebook format
        if not file_path.endswith((".py", ".md", ".qmd")):
            file_status.skipped = True
            file_status.message = f"Skipped: {file_path} (not a notebook file)"
            return file_status

        try:
            with capture_output() as (stdout, stderr, logs):
                load_result = get_notebook_status(file_path)
        except SyntaxError as e:
            # Handle syntax errors in notebooks
            self.errored = True
            file_status.failed = True
            file_status.message = f"Failed to parse: {file_path}"
            file_status.details = [f"SyntaxError: {e!s}"]
            return file_status
        except MarimoFileError as e:
            # Handle syntax errors in notebooks
            if self.ignore_scripts:
                # Skip this file silently when ignore_scripts is enabled
                file_status.skipped = True
                file_status.message = (
                    f"Skipped: {file_path} (not a marimo notebook)"
                )
                return file_status
            else:
                self.errored = True
                file_status.failed = True
                file_status.message = (
                    f"Not recognizable as a marimo notebook: {file_path}"
                )
                file_status.details = [f"MarimoFileError: {e!s}"]
                return file_status

        file_status.notebook = load_result.notebook
        file_status.contents = load_result.contents

        if load_result.status == "empty":
            file_status.skipped = True
            file_status.message = f"Skipped: {file_path} (empty file)"
        elif load_result.status == "invalid":
            # Markdown is skipped unconditionally: `marimo check` globs all
            # `.md`/`.qmd` files, and most are plain documentation. Failing on
            # them (as with non-marimo Python scripts) would be too noisy.
            if self.ignore_scripts or file_path.endswith((".md", ".qmd")):
                # Skip this file silently when ignore_scripts is enabled (or for plain markdown).
                file_status.skipped = True
                file_status.message = (
                    f"Skipped: {file_path} (not a marimo notebook)"
                )
                return file_status
            else:
                file_status.failed = True
                file_status.message = (
                    f"Failed to parse: {file_path} (not a valid notebook)"
                )
        elif load_result.notebook is not None:
            try:
                rule_engine = self._rule_engine_for_file(
                    file_path, load_result.notebook
                )
                # Check notebook with all rules including parsing
                file_status.diagnostics = await rule_engine.check_notebook(
                    load_result.notebook,
                    load_result.contents or "",
                    # Add parsing rule if there's captured output
                    stdout=stdout.getvalue().strip(),
                    stderr=stderr.getvalue().strip(),
                    logs=logs,
                )
            except Exception as e:
                # Handle other parsing errors
                self.errored = True
                file_status.failed = True
                file_status.message = f"Failed to process {file_path}"
                file_status.details = [str(e)]
        else:
            # Status is valid but no notebook - shouldn't happen but handle gracefully
            file_status.skipped = True
            file_status.message = f"Skipped: {file_path} (no notebook content)"

        # Ensure diagnostics list is initialized for cases where no processing happened
        if not hasattr(file_status, "diagnostics"):
            file_status.diagnostics = []

        return file_status

    async def _run_stream(
        self, files_to_check: list[Path]
    ) -> AsyncIterator[FileStatus]:
        """Asynchronously check files and yield results as they complete."""

        # Create tasks for all files
        tasks = [
            asyncio.create_task(self._process_single_file(file_path))
            for file_path in files_to_check
        ]

        # Yield results as they complete
        for task in asyncio.as_completed(tasks):
            file_status = await task
            yield file_status

    def _pipe_file_status(self, file_status: FileStatus) -> None:
        """Send file status through pipe for real-time output."""
        for diagnostic in file_status.diagnostics:
            will_fix = self.fix_files and (
                diagnostic.fixable is True
                or (diagnostic.fixable == "unsafe" and self.unsafe_fixes)
            )
            if not will_fix:
                self.issues_count += 1
            if diagnostic.severity == Severity.BREAKING:
                self.errored = True

        if file_status.failed:
            self.errored = True

        if not self.pipe:
            return

        if file_status.skipped:
            # Don't output skipped files unless they failed
            return
        elif file_status.failed:
            self.pipe(red(file_status.message))
            for detail in file_status.details:
                self.pipe(red(f"{detail}"))
        else:
            # Show diagnostics immediately as they're found
            for diagnostic in file_status.diagnostics:
                self.pipe(diagnostic.format(formatter=self.formatter))

    @staticmethod
    def _generate_file_contents_from_notebook(
        notebook: NotebookSerialization,
        filename: str,
        *,
        infer_types: TypeInferenceMode = "off",
        line_length: int = 79,
    ) -> str:
        """Generate file contents from notebook serialization."""
        converter = MarimoConvert.from_ir(notebook)

        with capture_output():
            if filename.endswith((".md", ".qmd")):
                return converter.to_markdown()
            else:
                return converter.to_py(
                    infer_types=infer_types, line_length=line_length
                )

    @staticmethod
    def _generate_file_contents(
        file_status: FileStatus,
        *,
        infer_types: TypeInferenceMode = "off",
        line_length: int = 79,
    ) -> str:
        """Generate file contents from notebook serialization."""
        if file_status.notebook is None:
            raise ValueError(
                "Cannot generate contents for file without notebook"
            )

        return Linter._generate_file_contents_from_notebook(
            file_status.notebook,
            file_status.file,
            infer_types=infer_types,
            line_length=line_length,
        )

    def run_streaming(
        self, files_to_check: AsyncIterator[Path] | Iterator[Path]
    ) -> None:
        """Run linting checks with real-time streaming output."""
        asyncio.run(self._run_streaming_async(files_to_check))

    async def _run_streaming_async(
        self, files_to_check: AsyncIterator[Path] | Iterator[Path]
    ) -> None:
        """Internal async implementation of run_streaming."""
        # Process files as they complete
        fixed_count = 0

        # Convert to async iterator and process
        async for file_path in _to_async_iterator(files_to_check):
            file_status = await self._process_single_file(file_path)
            self.files.append(file_status)

            # Stream output via pipe if available
            self._pipe_file_status(file_status)

            # Add to fix queue and potentially fix if requested
            if (
                self.fix_files
                and not (
                    file_status.skipped
                    or file_status.failed
                    or file_status.notebook is None
                )
                and await self.fix(file_status)
            ):
                fixed_count += 1
                if self.pipe:
                    self.pipe(f"Updated: {file_status.file}")

        self.fixed_count = fixed_count

    async def fix(self, file_status: FileStatus) -> bool:
        """Fix a single file and write to disk.

        Returns:
            True if file was modified and written, False otherwise
        """
        if file_status.notebook is None or file_status.contents is None:
            return False

        # Apply unsafe fixes if enabled
        modified_notebook = file_status.notebook
        if self.unsafe_fixes:
            # Collect diagnostics by rule code
            from collections import defaultdict

            from marimo._lint.rules.base import UnsafeFixRule

            diagnostics_by_rule = defaultdict(list)
            for diagnostic in file_status.diagnostics:
                if (
                    diagnostic.fixable == "unsafe"
                    and diagnostic.code in self.rule_lookup
                ):
                    diagnostics_by_rule[diagnostic.code].append(diagnostic)

            # Apply unsafe fixes once per rule
            for rule_code, diagnostics in diagnostics_by_rule.items():
                rule = self.rule_lookup[rule_code]
                if isinstance(rule, UnsafeFixRule):
                    # Apply fix once per rule with all its diagnostics
                    modified_notebook = rule.apply_unsafe_fix(
                        modified_notebook, diagnostics
                    )

        infer_types = self.infer_types
        line_length = self.line_length
        if infer_types is None or line_length is None:
            config = get_default_config_manager(
                current_path=file_status.file
            ).get_config(hide_secrets=False)
            formatting = config.formatting
            if infer_types is None:
                infer_types = formatting.infer_types
            if line_length is None:
                line_length = formatting.line_length

        # Generate file contents from (possibly modified) notebook
        generated_contents = Linter._generate_file_contents_from_notebook(
            modified_notebook,
            file_status.file,
            infer_types=infer_types,
            line_length=line_length,
        )

        # Only write if content changed (excluding __generated_with differences)
        if contents_differ_excluding_generated_with(
            file_status.contents, generated_contents
        ):
            await asyncio.to_thread(
                Path(file_status.file).write_text,
                generated_contents,
                encoding="utf-8",
            )
            return True

        return False

    def get_json_result(self) -> LintResultJSON:
        """Get complete JSON result with diagnostics and summary."""
        from marimo._lint.formatters import (
            FileErrorJSON,
            IssueJSON,
            JSONFormatter,
        )

        json_formatter = JSONFormatter()
        issues: list[IssueJSON] = []

        for file_status in self.files:
            if file_status.failed:
                # Add file-level errors
                error: FileErrorJSON = {
                    "type": "error",
                    "filename": file_status.file,
                    "error": file_status.message,
                }
                issues.append(error)
            elif not file_status.skipped:
                # Add diagnostics from successfully processed files
                for diagnostic in file_status.diagnostics:
                    diagnostic_dict = json_formatter.to_json_dict(
                        diagnostic, file_status.file
                    )
                    issues.append(diagnostic_dict)

        return LintResultJSON(
            issues=issues,
            summary={
                "total_files": len(self.files),
                "files_with_issues": len(
                    [
                        f
                        for f in self.files
                        if (f.diagnostics and not f.skipped and not f.failed)
                        or f.failed
                    ]
                ),
                "total_issues": self.issues_count,
                "fixed_issues": self.fixed_count,
                "errored": self.errored,
            },
        )
