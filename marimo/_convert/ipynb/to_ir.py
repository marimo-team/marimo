# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import io
import json
import logging
import re
import tokenize
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from pymdownx.superfences import RE_NESTED_FENCE_START  # type: ignore

from marimo._ast.cell import CellConfig
from marimo._ast.compiler import compile_cell
from marimo._ast.names import DEFAULT_CELL_NAME
from marimo._ast.variables import is_local
from marimo._ast.visitor import (
    Block,
    LexicalScope,
    NamedNode,
    ScopedVisitor,
    is_lazy_import,
)
from marimo._convert.common.format import (
    DEFAULT_MARKDOWN_PREFIX,
    markdown_to_marimo,
    needs_marimo_import,
)
from marimo._convert.ipynb.from_ir import NBCONVERT_REMOVE_INPUT_TAG
from marimo._runtime.dataflow.definitions import DefinitionRegistry
from marimo._schemas.serialization import (
    AppInstantiation,
    CellDef,
    Header,
    NotebookSerializationV1,
)
from marimo._types.ids import CellId_t

# Define a type for our 1:1 source-only transform functions
Transform = Callable[[list[str]], list[str]]


@dataclass
class CodeCell:
    source: str
    name: str = field(default_factory=lambda: DEFAULT_CELL_NAME)
    config: CellConfig = field(default_factory=CellConfig)


# Regex patterns for stripping bare <p>/<\/p> tags from Jupyter markdown cells.
# Only match bare <p> (no attributes) — styled tags like <p style="color: red">
# carry semantic meaning and must be preserved.
_BARE_OPEN_P_RE = re.compile(r"<p\s*>", re.IGNORECASE)
_ANY_OPEN_P_RE = re.compile(r"<p(?:\s[^>]*)?>", re.IGNORECASE)
_CLOSE_P_RE = re.compile(r"</p>", re.IGNORECASE)


def _strip_paragraph_tags(source: str) -> str:
    """Remove bare `<p>` / `</p>` HTML tags from markdown source.

    Jupyter markdown cells often wrap content in `<p>…</p>` tags which are
    redundant in plain markdown and can break LaTeX rendering inside
    `mo.md()`.

    Only bare `<p>` tags (without attributes) are removed.  Styled tags such
    as `<p style="color: red">` are preserved because they carry semantic
    meaning.  The matching `</p>` is only removed when it closes a bare
    `<p>`.

    Closing `</p>` tags for bare opens are replaced with a newline to
    preserve paragraph separation.  Content inside fenced code blocks is
    left untouched.
    """
    # Collect fenced code block spans so we can skip them.
    # Uses RE_NESTED_FENCE_START from pymdownx.superfences (already a marimo
    # dependency) instead of a hand-rolled regex.
    protected: list[tuple[int, int]] = []
    fence_marker: str | None = None
    block_start = 0
    pos = 0
    for line in source.split("\n"):
        if fence_marker is None:
            m = RE_NESTED_FENCE_START.match(line)
            if m:
                fence_marker = m.group("fence")
                block_start = pos
        else:
            stripped = line.strip()
            if stripped == fence_marker or (
                stripped.startswith(fence_marker)
                and stripped == stripped[0] * len(stripped)
            ):
                protected.append((block_start, pos + len(line)))
                fence_marker = None
        pos += len(line) + 1  # +1 for the newline

    def _in_protected(pos: int) -> bool:
        return any(s <= pos < e for s, e in protected)

    # Pair opening <p> tags with closing </p> using a simple stack.
    # Only mark pairs for removal when the opening tag is bare (no attrs).
    opens = list(_ANY_OPEN_P_RE.finditer(source))
    closes = list(_CLOSE_P_RE.finditer(source))

    remove_opens: list[re.Match[str]] = []
    remove_closes: list[re.Match[str]] = []
    stack: list[re.Match[str]] = []

    # Walk all tags in document order
    all_tags: list[tuple[int, str, re.Match[str]]] = []
    for m in opens:
        all_tags.append((m.start(), "open", m))
    for m in closes:
        all_tags.append((m.start(), "close", m))
    all_tags.sort(key=lambda t: t[0])

    for _pos, kind, match in all_tags:
        if _in_protected(match.start()):
            continue
        if kind == "open":
            stack.append(match)
        elif kind == "close" and stack:
            opener = stack.pop()
            if _BARE_OPEN_P_RE.fullmatch(opener.group()):
                remove_opens.append(opener)
                remove_closes.append(match)

    # Build set of (start, end) spans to remove, sorted end-to-start
    removals: list[tuple[int, int, str]] = []
    for m in remove_opens:
        removals.append((m.start(), m.end(), ""))
    for m in remove_closes:
        removals.append((m.start(), m.end(), "\n"))
    removals.sort(key=lambda t: t[0], reverse=True)

    # Use original offsets for both tag replacements and fenced blocks.
    parts: list[str] = []
    cursor = 0
    for start, end in [*protected, (len(source), len(source))]:
        prose: list[str] = []
        while removals and removals[-1][0] < start:
            tag_start, tag_end, replacement = removals.pop()
            prose.append(source[cursor:tag_start])
            prose.append(replacement)
            cursor = tag_end
        prose.append(source[cursor:start])
        parts.append(re.sub(r"\n{3,}", "\n\n", "".join(prose)))
        parts.append(source[start:end])
        cursor = end
    return "".join(parts).strip()


CellsTransform = Callable[[list[CodeCell]], list[CodeCell]]


def _identifiers(sources: list[str]) -> set[str]:
    names: set[str] = set()
    for source in sources:
        try:
            tokens = tokenize.generate_tokens(io.StringIO(source).readline)
            names.update(
                unicodedata.normalize("NFKC", t.string)
                for t in tokens
                if t.type == tokenize.NAME
            )
        except (SyntaxError, tokenize.TokenError):
            continue
    return names


def _fresh_name(base: str, taken: set[str]) -> str:
    if base not in taken:
        taken.add(base)
        return base
    return next(_numbered_names(base, taken))


def _numbered_names(base: str, taken: set[str]) -> Iterator[str]:
    for index in count(1):
        name = f"{base}_{index}"
        if name not in taken:
            taken.add(name)
            yield name


def transform_fixup_multiple_definitions(sources: list[str]) -> list[str]:
    """Make repeated non-import definitions private when used only within a cell."""
    # Only conflicts and references matter here. Building edges between
    # every pair of cells that read and redefine a name is quadratic.
    definitions = DefinitionRegistry()
    shared: set[str] = set()
    try:
        for i, source in enumerate(sources):
            cell = compile_cell(source, cell_id=CellId_t(str(i)))
            shared.update(cell.refs)
            # Keep the first import public. Eager reads before a reimport
            # and string annotations can depend on its original name.
            shared.update(item.definition for item in cell.imports)
            for name, data in cell.variable_data.items():
                definitions.register_definition(cell.cell_id, name, data)
    except SyntaxError:
        return sources

    private = {name for name, _ in definitions.get_multiply_defined()} - shared
    if not private:
        return sources

    taken = _identifiers(sources)
    name_transformations = {
        name: _fresh_name(f"_{name}", taken) for name in sorted(private)
    }
    return [
        _rename_in_scope(source, name_transformations) for source in sources
    ]


def transform_add_marimo_import(sources: list[CodeCell]) -> list[CodeCell]:
    """
    Add an import statement for marimo if any cell uses
    the `mo.md` or `mo.sql` functions.
    """
    if needs_marimo_import([cell.source for cell in sources]):
        return [CodeCell("import marimo as mo")] + sources
    return sources


def transform_add_subprocess_import(
    sources: list[CodeCell], exclamation_metadata: ExclamationMarkResult | None
) -> list[CodeCell]:
    """
    Add an import statement for subprocess if any cell uses subprocess.call.
    """
    # Check if subprocess import is needed
    if not exclamation_metadata or not exclamation_metadata.needs_subprocess:
        return sources

    def has_subprocess_import(cell: str) -> bool:
        # Quick check
        if "import subprocess" not in cell:
            return False

        def is_in_import_line(line: str) -> bool:
            stripped = line.strip()
            return stripped.startswith("import subprocess")

        # Slow check
        lines = cell.strip().split("\n")
        return any(is_in_import_line(line) for line in lines)

    already_has_subprocess_import = any(
        has_subprocess_import(cell.source) for cell in sources
    )
    if already_has_subprocess_import:
        return sources

    # Add subprocess import at the beginning
    return [CodeCell("import subprocess")] + sources


def transform_magic_commands(sources: list[str]) -> list[str]:
    """
    Transform Jupyter magic commands to their marimo equivalents
    or comment them out.

    In the transformer helper methods, command is the magic command
    starting with either % or %%; source is the args of the command
    for a single line magic or the entire cell source for a double line magic

    For example:

    %load_ext autoreload

    yields command == "%load_ext", source = "autoreload", but

    %%sql
    SELECT * FROM TABLE (
    ...
    )

    yields command == "%%sql", source ==
        SELECT * FROM TABLE (
        ...
        )
    """

    def magic_sql(source: str, command: str) -> str:
        """
        Transform SQL magic into marimo SQL functions.

        %%sql
        SELECT * FROM table

        to

        _df = mo.sql('''
        SELECT * FROM table
        ''')
        """
        del command
        source = source.strip()
        return f'_df = mo.sql("""\n{source}\n""")'

    def magic_remove(source: str, command: str) -> str:
        """
        Remove the magic but keep the source code.
        """
        double = command.startswith("%%")
        if not double:
            return "\n".join(
                [
                    "# magic command not supported in marimo; please file an issue to add support",
                    f"# {command + ' ' + source}",
                ]
            )

        result = [
            "# magic command not supported in marimo; please file an issue to add support",
            f"# {command}",
        ]
        if source:
            result.append(source)
        return "\n".join(result)

    def magic_already_supported(source: str, command: str) -> str:
        """
        Remove the magic but keep the source code.
        """
        double = command.startswith("%%")
        if not double:
            return f"# {(command + ' ' + source)!r} command supported automatically in marimo"

        result = [
            f"# {command!r} command supported automatically in marimo",
        ]
        if source:
            result.append(source)
        return "\n".join(result)

    def magic_mkdir(source: str, command: str) -> str:
        """
        Transform mkdir magic into marimo mkdir functions.

        %mkdir path/to/directory

        to

        import os
        os.makedirs('path/to/directory', exist_ok=True)
        """
        del command
        return f"import os\nos.makedirs({source!r}, exist_ok=True)"

    def magic_cd(source: str, command: str) -> str:
        """
        Transform cd magic into marimo cd functions.

        %cd path/to/directory

        to

        import os
        os.chdir('path/to/directory')
        """
        del command
        return f"import os\nos.chdir({source!r})"

    def magic_html(source: str, command: str) -> str:
        """
        Transform html magic into marimo html functions.

        %html <h1>Heading</h1>

        to

        mo.Html('<h1>Heading</h1>')
        """
        del command
        return f"mo.Html({source!r})"

    def magic_ls(source: str, command: str) -> str:
        """
        Transform ls magic into marimo ls functions.

        %ls

        to

        import os
        os.listdir()
        """
        del command, source
        return "import os\nos.listdir()"

    def magic_bash(source: str, command: str) -> str:
        """
        Transform bash magic into marimo bash functions.

        %bash echo "Hello, world!"

        to

        mo.bash('echo "Hello, world!"')
        """
        del command
        return f"import subprocess\nsubprocess.run({source!r}, shell=True)"

    def magic_env(source: str, command: str) -> str:
        """
        Transform env magic into marimo env functions

        %env VAR_NAME=VALUE

        to

        import os
        os.environ['VAR_NAME'] = 'VALUE'
        """

        if "=" not in source:
            return magic_remove(source, command)
        key, value = source.split("=", 1)
        key = key.strip()
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in ("'", '"')
        ):
            value = value[1:-1]
        return f"import os\nos.environ[{key!r}] = {value!r}"

    def comment_out_code(source: str) -> str:
        if source.strip():
            return "\n".join(f"# {line}" for line in source.split("\n"))
        return source

    magics: dict[str, Callable[[str, str], str]] = {
        "sql": magic_sql,
        "mkdir": magic_mkdir,
        "cd": magic_cd,
        "html": magic_html,
        "bash": magic_bash,
        "!": magic_bash,
        "ls": magic_ls,
        "load_ext": magic_remove,
        "env": magic_env,
        # Already supported in marimo, can just comment out the magic
        "pip": magic_already_supported,
        "matplotlib": magic_already_supported,
        "autoreload": magic_already_supported,
        # Remove the magic, but keep the code as is
        "timeit": magic_remove,
        "time": magic_remove,
        # Everything else is not supported and will be commented out
    }

    def transform_single_line_magic(line: str) -> str:
        pieces = line.strip().lstrip("%").split()
        magic_cmd, args = pieces[0], pieces[1:]
        rest = " ".join(args)
        if magic_cmd in magics:
            return magics[magic_cmd](rest, "%" + magic_cmd)
        return magic_remove(rest, "%" + magic_cmd)

    def transform(cell: str) -> str:
        stripped = cell.strip()

        # Multi-line magic
        if stripped.startswith("%%"):
            magic, rest = stripped.split("\n", 1)
            magic_cmd = magic.strip().split(" ")[0].lstrip("%")
            if magic_cmd in magics:
                return magics[magic_cmd](rest, magic)
            return magic_remove(comment_out_code(rest), magic)

        # Single-line magic
        lines = stripped.split("\n")
        result = []
        if not any(line.startswith("%") for line in lines):
            return cell

        for line in lines:
            result.append(
                transform_single_line_magic(line)
                if line.startswith("%")
                else line
            )
        return "\n".join(result)

    return [transform(cell) for cell in sources]


@dataclass
class ExclamationCommandResult:
    """Result of processing a single exclamation command."""

    replacement: str
    pip_packages: list[str]
    needs_subprocess: bool


@dataclass
class ExclamationMarkResult:
    """Result of processing all exclamation mark commands in sources."""

    transformed_sources: list[str]
    pip_packages: list[str]
    needs_subprocess: bool


def _pass_if_indented(indent_level: int) -> str:
    if indent_level > 0:
        return "pass  "
    return ""


def _is_git_url(package: str) -> bool:
    return package.startswith("git+") or (
        "://" in package
        and package.rstrip("/").endswith(".git")
        and " @ " not in package
    )


def _editable_requirement(value: str) -> str | None:
    """Keep direct references and bare Git URLs, skipping local paths."""
    from packaging.requirements import InvalidRequirement, Requirement

    try:
        requirement = Requirement(value)
    except InvalidRequirement:
        return value if _is_git_url(value) else None
    if not requirement.url:
        return None

    # The spacing around @ in str(requirement) varies by packaging version.
    name, _, reference = value.partition("@")
    return f"{name.rstrip()} @ {reference.lstrip()}"


def _normalize_git_url_package(package: str) -> str:
    """
    Normalize git URL packages to PEP 508 format.

    Converts:
        git+https://github.com/user/repo.git
    To:
        repo @ git+https://github.com/user/repo.git

    Returns the package as-is if it's not a git URL.
    """
    if _is_git_url(package):
        import urllib.parse

        # Extract the repo name from the URL
        if package.startswith("git+"):
            url_without_prefix = package[4:]  # Remove "git+"
        else:
            url_without_prefix = package

        # Parse the URL to extract the path
        parsed = urllib.parse.urlparse(url_without_prefix)
        path = parsed.path

        # Get the last part of the path as the repo name
        repo_name = path.rstrip("/").split("/")[-1]

        # Remove .git extension if present
        repo_name = repo_name.removesuffix(".git")

        # If we couldn't extract a name, use a placeholder
        if not repo_name:
            repo_name = "package"

        # Ensure the URL has git+ prefix
        if not package.startswith("git+"):
            package = f"git+{package}"

        return f"{repo_name} @ {package}"

    return package


_PIP_INSTALL_OPTIONS_WITH_VALUE = {
    "-C",
    "-P",
    "-b",
    "-c",
    "-f",
    "-i",
    "-p",
    "-r",
    "-t",
    "--abi",
    "--allow-insecure-host",
    "--build-constraint",
    "--build-constraints",
    "--cache-dir",
    "--cert",
    "--client-cert",
    "--config-setting",
    "--config-settings",
    "--constraint",
    "--constraints",
    "--default-index",
    "--exclude-newer",
    "--extra",
    "--extra-index-url",
    "--find-links",
    "--group",
    "--implementation",
    "--index",
    "--index-strategy",
    "--index-url",
    "--keyring-provider",
    "--link-mode",
    "--log",
    "--no-binary",
    "--only-binary",
    "--overrides",
    "--platform",
    "--prefix",
    "--prerelease",
    "--progress-bar",
    "--proxy",
    "--python",
    "--python-platform",
    "--python-version",
    "--reinstall-package",
    "--report",
    "--requirement",
    "--requirements",
    "--resolution",
    "--retries",
    "--root",
    "--root-user-action",
    "--src",
    "--target",
    "--timeout",
    "--torch-backend",
    "--trusted-host",
    "--upgrade-package",
    "--upgrade-strategy",
}


def _extract_pip_install(
    command_line: str, command_tokens: list[str], indent_level: int = 0
) -> ExclamationCommandResult:
    if "install" not in command_tokens:
        return _shlex_to_subprocess_call(
            command_line, command_tokens, indent_level
        )

    install_idx = command_tokens.index("install")

    # Collect packages and items for display, skipping flags
    packages = []  # Actual packages (no templates)
    templates = []  # Template placeholders
    tokens = iter(command_tokens[install_idx + 1 :])
    for token in tokens:
        if token.startswith("-"):
            option, sep, value = token.partition("=")
            if option in ("-e", "--editable"):
                if not sep:
                    value = next(tokens, "")
                if requirement := _editable_requirement(value):
                    packages.append(requirement)
            elif token in _PIP_INSTALL_OPTIONS_WITH_VALUE:
                next(tokens, None)
            continue
        # Template placeholders stop package collection
        if token.startswith("{") and token.endswith("}"):
            templates.append(token)
            break
        packages.append(token)

    # Normalize git URLs to PEP 508 format
    pip_packages = [_normalize_git_url_package(p) for p in packages]

    # For display: show templates only if there are no real packages
    display_items = packages if packages else templates

    # Comment out the pip command, showing items in comment
    # Add pass for indented commands to prevent empty blocks
    replacement = (
        f"{_pass_if_indented(indent_level)}# packages added via marimo's "
        f"package management: {' '.join(display_items)} !{command_line}"
    )
    return ExclamationCommandResult(replacement, pip_packages, False)


def _is_compilable_expression(expr: str) -> bool:
    """Check if expression is valid Python that can be compiled.

    Args:
        expr: The expression to check (without surrounding braces)

    Returns:
        True if the expression can be compiled as valid Python, False otherwise
    """
    try:
        compile(expr, "<string>", "eval")
        return True
    except (SyntaxError, ValueError):
        return False


def _shlex_to_subprocess_call(
    command_line: str, command_tokens: list[str], indent_level: int = 0
) -> ExclamationCommandResult:
    """Convert a shell command to subprocess.call([...])

    Template placeholders {expr} are converted to str(expr) if expr is valid Python.
    If any template contains invalid Python, the entire command is commented out.

    Args:
        command_line: The command string
        command_tokens: Tokenized command
        indent_level: Number of indents for the examined line.
    """
    # First pass: check if any template is invalid
    for token in command_tokens:
        if token.startswith("{") and token.endswith("}"):
            expr = token[1:-1]
            if not _is_compilable_expression(expr):
                # Comment out entire command if any template is invalid
                # Always add pass to prevent empty blocks
                return ExclamationCommandResult(
                    f"# Note: Command contains invalid template expression\n"
                    f"{_pass_if_indented(indent_level)}# !{command_line}",
                    [],
                    False,  # No subprocess needed
                )

    # Second pass: convert templates to str() calls
    processed_tokens = []
    for token in command_tokens:
        if token.startswith("{") and token.endswith("}"):
            expr = token[1:-1]
            # Convert to str() call
            processed_tokens.append(f"str({expr})")
        else:
            processed_tokens.append(repr(token))

    # Build the subprocess call with processed tokens
    tokens_str = "[" + ", ".join(processed_tokens) + "]"
    command = "\n".join(
        [f"#! {command_line}", f"subprocess.call({tokens_str})"]
    )
    return ExclamationCommandResult(command, [], True)


def _handle_exclamation_command(
    command_line: str, indent_level: int = 0
) -> ExclamationCommandResult:
    """
    Process an exclamation command line.

    Args:
        command_line: The command to process (without the leading !)
        indent_level: Column position of the ! (0 = top-level, >0 = indented)

    Returns: (replacement_text, pip_packages, needs_subprocess)
    """
    import shlex

    # Split command to check first token
    try:
        command_tokens = shlex.split(command_line)
    except ValueError:
        command_tokens = command_line.split()

    if not command_tokens:
        return ExclamationCommandResult(f"# !{command_line}", [], False)

    # scrub past tokens until pip
    # For instance in the case `uv pip install ...`
    for i, token in enumerate(command_tokens):
        if token.startswith("pip"):
            # Pip installs always use marimo's package management (never subprocess)
            return _extract_pip_install(
                command_line, command_tokens[i:], indent_level
            )

    # Replace with subprocess.call()
    return _shlex_to_subprocess_call(
        command_line, command_tokens, indent_level
    )


def _normalize_package_name(name: str) -> str:
    """Normalize a package name per PEP 503.

    PEP 503 specifies that package names should be normalized by:
    - Converting to lowercase
    - Replacing underscores, periods, and consecutive dashes with single dashes

    Args:
        name: Package name to normalize

    Returns:
        Normalized package name
    """
    return re.sub(r"[-_.]+", "-", name.lower())


def _extract_package_name(pkg: str) -> str:
    """Extract and normalize the base package name from a package specification.

    Handles version specifiers, extras, and VCS URLs.
    Returns normalized names per PEP 503.

    Args:
        pkg: Package specification (e.g., "numpy>=1.0", "package[extra]", "name @ git+...")

    Returns:
        Normalized base package name (e.g., "numpy", "package", "name")
    """
    # Handle PEP 508 URL format: "name @ git+..."
    if " @ " in pkg:
        name = pkg.split(" @ ", maxsplit=1)[0].strip()
        return _normalize_package_name(name)

    # Strip version specifiers and extras
    name = re.split(r"[=<>~\[]+", pkg)[0].strip()
    return _normalize_package_name(name)


def _resolve_pip_packages(packages: list[str]) -> list[str]:
    """Resolve pip packages using uv for validation, returning only direct packages.

    Uses uv pip compile to validate packages and resolve conflicts, but filters
    the output to only include packages that were originally requested (not
    transitive dependencies).

    For git URLs, preserves the full PEP 508 format (e.g., "name @ git+...").

    Args:
        packages: List of package specifications (may have duplicates/conflicts)

    Returns:
        Resolved and sorted list of direct packages only
    """
    if not packages:
        return []

    import subprocess
    import tempfile
    from pathlib import Path

    # Build a mapping from normalized name to original package spec
    # For git URLs, we want to preserve the full URL format
    original_specs: dict[str, str] = {}
    for pkg in packages:
        name = _extract_package_name(pkg)
        # For git URLs (PEP 508 format), preserve the full spec
        if " @ " in pkg:
            original_specs[name] = pkg
        else:
            # For regular packages, just use the normalized name
            original_specs[name] = name

    original_names = set(original_specs.keys())

    # Try using uv pip compile to validate/resolve conflicts
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            req_file = Path(tmpdir) / "requirements.in"
            out_file = Path(tmpdir) / "requirements.txt"

            # Write packages to temp file
            req_file.write_text("\n".join(packages))

            # Run uv pip compile
            result = subprocess.run(
                [
                    "uv",
                    "pip",
                    "compile",
                    str(req_file),
                    "--output-file",
                    str(out_file),
                    # Build not needed for best effort
                    "--no-build",
                    # Ignore uv.toml/pyproject.toml
                    "--no-config",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )

            if result.returncode == 0 and out_file.exists():
                # Parse resolved requirements, filtering to only direct packages
                resolved = []
                for line in out_file.read_text().splitlines():
                    line = line.strip()
                    # Skip comments and empty lines
                    if line and not line.startswith("#"):
                        # Extract package name
                        pkg_name = _extract_package_name(line)
                        # Only include if it was in the original request
                        if pkg_name in original_names:
                            # Use the original spec (preserves git URLs)
                            resolved.append(original_specs[pkg_name])
                return sorted(set(resolved))
    except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
        # uv not available or failed, fall through to unpinning
        pass

    # Fallback: deduplicate and return original specs
    return sorted(original_specs.values())


def transform_exclamation_mark(sources: list[str]) -> ExclamationMarkResult:
    """
    Implementation of exclamation mark transform.

    Uses tokenization to detect: newline + "!" + optional whitespace + command
    """
    from tokenize import (
        COMMENT,
        ENCODING,
        ERRORTOKEN,
        INDENT,
        NEWLINE,
        NL,
        OP,
        TokenInfo,
        tokenize,
    )

    all_pip_packages: list[str] = []
    any_needs_subprocess = False
    transformed_sources: list[str] = []

    for cell in sources:
        try:
            tokens = list(tokenize(io.BytesIO(cell.encode("utf-8")).readline))
        except Exception:
            # If tokenization fails, return cell unchanged
            transformed_sources.append(cell)
            continue

        # Track which lines have ! commands and their replacements
        line_replacements: dict[int, str] = {}  # line_num -> replacement_text
        in_exclaim = False
        exclaim_tokens: list[TokenInfo] = []
        trailing_comment = None
        exclaim_line_num = None
        exclaim_indent_level = 0

        for i, token in enumerate(tokens):
            # Check for newline + ! pattern (or ! at start after ENCODING)
            # ! is OP in Python 3.12+ and ERRORTOKEN in Python 3.10/3.11
            # Can also appear after INDENT for indented cells
            if (
                token.string == "!"
                and token.type in (OP, ERRORTOKEN)
                and i > 0
                and tokens[i - 1].type in (NEWLINE, NL, ENCODING, INDENT)
            ):
                in_exclaim = True
                exclaim_tokens = []
                trailing_comment = None
                exclaim_line_num = token.start[0]
                exclaim_indent_level = token.start[
                    1
                ]  # Column position = indentation
                continue  # Skip the ! token

            elif in_exclaim:
                if token.type in (NEWLINE, NL):
                    # End of exclamation command - process it
                    # Check if last token was a comment
                    if exclaim_tokens and exclaim_tokens[-1].type == COMMENT:
                        trailing_comment = exclaim_tokens.pop()

                    # Extract command from collected tokens by reconstructing from source
                    if exclaim_tokens:
                        # Reconstruct command from original source using token positions
                        # This properly handles multi-line commands with backslash continuations
                        first_token = exclaim_tokens[0]
                        last_token = exclaim_tokens[-1]

                        # Get line numbers (1-indexed)
                        start_line_num = first_token.start[0]
                        end_line_num = last_token.end[0]
                        start_col = first_token.start[1]
                        end_col = last_token.end[1]

                        # Split cell into lines for extraction
                        cell_lines = cell.split("\n")

                        if start_line_num == end_line_num:
                            # Single line command
                            command_line = cell_lines[start_line_num - 1][
                                start_col:end_col
                            ].strip()
                        else:
                            # Multi-line command - extract across lines
                            parts = []
                            # First line
                            parts.append(
                                cell_lines[start_line_num - 1][start_col:]
                            )
                            # Middle lines
                            for line_idx in range(
                                start_line_num, end_line_num - 1
                            ):
                                parts.append(cell_lines[line_idx])
                            # Last line
                            parts.append(
                                cell_lines[end_line_num - 1][:end_col]
                            )

                            # Join and remove backslash continuations
                            full_text = "\n".join(parts)
                            # Remove backslash line continuations
                            command_line = full_text.replace(
                                "\\\n", " "
                            ).strip()
                            # Normalize whitespace
                            command_line = " ".join(command_line.split())
                    else:
                        command_line = ""

                    result = _handle_exclamation_command(
                        command_line, indent_level=exclaim_indent_level
                    )

                    all_pip_packages.extend(result.pip_packages)
                    any_needs_subprocess |= result.needs_subprocess

                    if exclaim_line_num is not None:
                        line_replacements[exclaim_line_num] = (
                            result.replacement
                        )
                        # Store replacement for this line
                        if trailing_comment:
                            line_replacements[exclaim_line_num] += (
                                "\n" + trailing_comment.string
                            )

                        # For multi-line commands, mark continuation lines for removal
                        if exclaim_tokens:
                            last_token = exclaim_tokens[-1]
                            end_line_num = last_token.end[0]
                            # Mark all continuation lines (after the first) as removed
                            for line_num in range(
                                exclaim_line_num + 1, end_line_num + 1
                            ):
                                line_replacements[line_num] = None  # type: ignore

                    in_exclaim = False
                else:
                    # Collect tokens that are part of the command
                    exclaim_tokens.append(token)

        # Apply replacements to the cell
        if line_replacements:
            lines = cell.split("\n")
            new_lines = []
            for line_num, line in enumerate(lines, start=1):
                if line_num in line_replacements:
                    replacement = line_replacements[line_num]
                    # None means skip this line (multi-line continuation)
                    if replacement is None:
                        continue
                    # Preserve indentation from original line
                    indent = (len(line) - len(line.lstrip())) * " "
                    replacements = replacement.split("\n")
                    # Add indentation to replacement
                    indented_replacement = [
                        indent + replacement for replacement in replacements
                    ]
                    new_lines.extend(indented_replacement)
                else:
                    new_lines.append(line)
            transformed_sources.append("\n".join(new_lines))
        else:
            transformed_sources.append(cell)

    # Resolve packages using uv (or unpin if unavailable)
    resolved_packages = _resolve_pip_packages(all_pip_packages)

    return ExclamationMarkResult(
        transformed_sources=transformed_sources,
        pip_packages=resolved_packages,
        needs_subprocess=any_needs_subprocess,
    )


def _rename_in_scope(
    source: str,
    references: Mapping[str, str],
    redefinitions: Mapping[str, str] | None = None,
) -> str:
    """Use the previous cell's binding until the name is redefined."""
    if not references and not redefinitions:
        return source
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source

    def definition(name: str) -> str:
        if redefinitions and name in redefinitions:
            return redefinitions[name]
        return references.get(name, name)

    changed = False
    dotted: set[ast.alias] = set()
    reads: list[tuple[ast.Name, str, list[Block]]] = []

    def on_read(node: ast.Name) -> None:
        name = (
            definition(node.id)
            if node.id in visitor.defs
            else references.get(node.id, node.id)
        )
        if name == node.id:
            return
        scopes = []
        for block in visitor.visible_blocks():
            if (
                block is visitor.block_stack[0]
                or node.id in block.global_names
            ):
                break
            if block.scope_kind is LexicalScope.FUNCTION:
                scopes.append(block)
            elif block.is_defined(node.id):
                return
            elif block.scope_kind is LexicalScope.CLASS:
                scopes.append(block)
        reads.append((node, name, scopes))

    def on_def(node: NamedNode, name: str, block_stack: list[Block]) -> None:
        nonlocal changed
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            on_read(node)
            return
        if len(block_stack) > 1 and name not in block_stack[-1].global_names:
            return
        new_name = definition(name)
        if name == new_name:
            return
        if isinstance(node, ast.Name):
            node.id = new_name
        elif isinstance(node, ast.alias):
            if node.asname is None and "." in node.name:
                dotted.add(node)
            node.asname = new_name
        elif isinstance(node, ast.MatchMapping):
            node.rest = new_name
        elif isinstance(node, (ast.Global, ast.arg)):
            return
        else:
            node.name = new_name
        changed = True

    def on_ref(node: NamedNode) -> None:
        if isinstance(node, ast.Name):
            on_read(node)

    visitor = ScopedVisitor(ignore_local=True, on_def=on_def, on_ref=on_ref)
    try:
        visitor.visit(tree)
    except SyntaxError:
        # NB. the visitor raises on constructs marimo rejects, such as
        # `import *`. Keep the cell as-is.
        return source

    # A later local import captures a function's reads. A class that binds
    # the name later instead looks it up in globals, skipping outer functions.
    for node, name, scopes in reads:
        owner = next(
            (scope for scope in scopes if scope.is_defined(node.id)), None
        )
        if owner is None or owner.scope_kind is LexicalScope.CLASS:
            node.id = name
            changed = True

    taken = _identifiers([ast.unparse(tree)]) if dotted else set()
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.Global):
            names = [definition(name) for name in stmt.names]
            changed |= names != stmt.names
            stmt.names = names
        elif dotted and isinstance(stmt, ast.Import):
            # An alias on import a.b would bind a.b instead of a.
            aliases = []
            for alias in stmt.names:
                aliases.append(alias)
                if alias in dotted:
                    root = alias.name.split(".")[0]
                    aliases.append(ast.alias(name=root, asname=alias.asname))
                    alias.asname = _fresh_name(
                        "_" + alias.name.replace(".", "_"), taken
                    )
            stmt.names = aliases
    return ast.unparse(tree) if changed else source


def _transform_aug_assign(
    sources: list[str], remappings: dict[int, dict[str, str]]
) -> list[str]:
    new_sources = sources.copy()
    for i, source in enumerate(sources):
        if i not in remappings:
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue

        made_changes = False

        class AugAssignTransformer(ast.NodeTransformer):
            renamed = remappings[i]

            def visit_AugAssign(self, node: ast.AugAssign) -> ast.stmt:
                nonlocal made_changes
                if (
                    not isinstance(node.target, ast.Name)
                    or node.target.id not in self.renamed
                ):
                    return node
                made_changes = True
                return ast.Assign(
                    targets=[node.target],
                    value=ast.BinOp(
                        left=node.target, op=node.op, right=node.value
                    ),
                )

        transformed = ast.fix_missing_locations(
            AugAssignTransformer().visit(tree)
        )
        if made_changes:
            new_sources[i] = ast.unparse(transformed)

    return new_sources


def transform_duplicate_definitions(sources: list[str]) -> list[str]:
    """
    Rename variables with duplicate definitions across multiple cells,
    even when the variables are declared in one cell and used in another.

    We assume top-to-bottom execution. Each redefinition gets a numbered
    name. A reference uses the latest definition from an earlier cell. An
    augmented assignment is expanded first, so `a += 2` reads the previous
    cell's `a`.

    ```
    # Cell 1
    a = 1

    # Cell 2
    print(a)

    # Cell 3
    a += 2

    # Cell 4
    a = 3
    print(a)
    ```

    Then we transform it to:

    ```
    # Cell 1
    a = 1

    # Cell 2
    print(a)

    # Cell 3
    a_1 = a + 2

    # Cell 4
    a_2 = 3
    print(a_2)
    ```
    """

    definitions: dict[str, list[int]] = defaultdict(list)
    for i, source in enumerate(sources):
        visitor = ScopedVisitor("", ignore_local=True)
        try:
            visitor.visit(ast.parse(source))
        except SyntaxError:
            continue
        for name in visitor.defs:
            if not is_local(name):
                definitions[name].append(i)

    if all(len(cells) == 1 for cells in definitions.values()):
        return sources

    taken = _identifiers(sources) | definitions.keys()
    name_mappings: dict[int, dict[str, str]] = defaultdict(dict)
    for name, cells in definitions.items():
        available = _numbered_names(name, taken)
        for cell in cells[1:]:
            name_mappings[cell][name] = next(available)

    sources = _transform_aug_assign(sources, name_mappings)
    references: dict[str, str] = {}
    result = []
    for i, source in enumerate(sources):
        redefinitions = name_mappings.get(i, {})
        result.append(_rename_in_scope(source, references, redefinitions))
        references.update(redefinitions)
    return result


def bind_cell_metadata(
    sources: list[str], metadata: list[dict[str, Any]], hide_flags: list[bool]
) -> list[CodeCell]:
    """
    One-time transformation that binds sources and (ipynb) metadata into CodeCell objects.

    This marks the boundary between source-only transformations and cell-level transformations.

    - If "hide-cell" or the standard nbconvert "remove-input" tag is present,
      the cell is marked hidden (and the tag is consumed).
    - The Jupyter UI hint `metadata.jupyter.source_hidden` is also treated as
      a hidden-code signal.
    - Remaining tags (if any) are inserted as a comment at the top of the source.
    - If marimo-specific metadata is present, it is used to restore cell config.
    """
    cells: list[CodeCell] = []
    for source, meta, hide_code in zip(
        sources, metadata, hide_flags, strict=False
    ):
        tags: set[str] = set(meta.get("tags", []))

        # The `remove-input` tag and `jupyter.source_hidden` flag are emitted by
        # marimo's ipynb exporter (and recognized by nbconvert / JupyterLab /
        # VS Code) to indicate hidden code. Consume them here so they don't
        # leak back into the .py source as a stray comment.
        had_remove_input = NBCONVERT_REMOVE_INPUT_TAG in tags
        tags.discard(NBCONVERT_REMOVE_INPUT_TAG)
        source_hidden = bool(meta.get("jupyter", {}).get("source_hidden"))

        # Extract marimo-specific cell config if present
        marimo_meta = meta.get("marimo", {})
        marimo_config = marimo_meta.get("config", {})
        name = marimo_meta.get("name", DEFAULT_CELL_NAME)

        # Determine hide_code with priority: marimo config > tags > hide_flags default
        if "hide_code" in marimo_config:
            hide_code = marimo_config["hide_code"]
        elif "hide-cell" in tags:
            tags.discard("hide-cell")
            hide_code = True
        elif had_remove_input or source_hidden:
            hide_code = True
        elif "marimo" in meta:
            # Cell was created by marimo; marimo would have stored hide_code=True
            # explicitly if needed, so default to False instead of is_markdown
            hide_code = False

        if tags:
            source = f"# Cell tags: {', '.join(sorted(tags))}\n{source}"

        cells.append(
            CodeCell(
                source=source,
                name=name,
                # Restore every config key the exporter wrote (column,
                # disabled, expand_output, ...); hide_code is resolved above
                # since tags and Jupyter hints can also set it.
                config=CellConfig.from_dict(
                    {**marimo_config, "hide_code": hide_code}
                ),
            )
        )
    return cells


@dataclass(frozen=True)
class _ImportTarget:
    path: str
    binds_root: bool
    lazy: bool

    @classmethod
    def from_alias(
        cls, stmt: ast.Import | ast.ImportFrom, alias: ast.alias
    ) -> _ImportTarget:
        if isinstance(stmt, ast.ImportFrom):
            prefix = "." * stmt.level
            if stmt.module:
                prefix += stmt.module + "."
            return cls(prefix + alias.name, False, is_lazy_import(stmt))

        binds_root = alias.asname is None and "." in alias.name
        return cls(alias.name, binds_root, is_lazy_import(stmt))


def _import_fallback(name: str, *, maybe_unbound: bool) -> ast.stmt:
    # The renaming pass turns m = m into m_1 = m.
    source = f"{name} = {name}"
    if maybe_unbound:
        source = f"try:\n    {source}\nexcept NameError:\n    pass"
    return ast.parse(source).body[0]


def _deduplicate_imports(
    tree: ast.Module,
    bindings: dict[str, _ImportTarget | None],
    imported: set[str],
) -> bool:
    """Only unconditional, module-level imports can be safely deduplicated."""
    changed = False
    defined_here: set[str] = set()
    fallbacks: dict[ast.stmt, list[tuple[str, bool]]] = defaultdict(list)
    kept: list[ast.stmt] = []
    for stmt in tree.body:
        if not isinstance(stmt, (ast.Import, ast.ImportFrom)):
            visitor = ScopedVisitor("", ignore_local=True)
            visitor.visit(stmt)
            for name in visitor.deleted_refs:
                bindings.pop(name, None)
            conditional = isinstance(
                stmt,
                (
                    ast.If,
                    ast.Try,
                    ast.TryStar,
                    ast.Match,
                    ast.For,
                    ast.AsyncFor,
                    ast.While,
                ),
            )
            for name, data in sorted(visitor.variable_data.items()):
                if is_local(name):
                    continue
                nested_import = any(item.kind == "import" for item in data)
                if nested_import:
                    imported.add(name)
                if (
                    name in bindings
                    and name not in defined_here
                    and (conditional or nested_import)
                ):
                    fallbacks[stmt].append((name, bindings[name] is None))
                bindings[name] = None
                defined_here.add(name)
            kept.append(stmt)
            continue

        aliases: list[ast.alias] = []
        for alias in stmt.names:
            name = alias.asname or alias.name.split(".")[0]
            if name == "*":
                bindings.clear()
            elif not is_local(name):
                imported.add(name)
                target = _ImportTarget.from_alias(stmt, alias)
                if bindings.get(name) == target:
                    changed = True
                    continue
                defined_here.add(name)
                bindings[name] = target
            aliases.append(alias)
        if aliases:
            stmt.names = aliases
            kept.append(stmt)
    # A skipped assignment can precede the first import of the name.
    # Seed the previous value before either branch has a chance to run.
    tree.body = []
    for stmt in kept:
        for name, maybe_unbound in fallbacks.get(stmt, ()):
            if name in imported:
                tree.body.append(
                    _import_fallback(name, maybe_unbound=maybe_unbound)
                )
                changed = True
        tree.body.append(stmt)
    return changed


def transform_remove_duplicate_imports(sources: list[str]) -> list[str]:
    """Drop imports only while the same name still refers to the same target."""
    # None marks a name that may be bound, but not to a known import.
    bindings: dict[str, _ImportTarget | None] = {}
    imported: set[str] = set()
    result: list[str] = []
    for source in sources:
        try:
            tree = ast.parse(source)
            if _deduplicate_imports(tree, bindings, imported):
                source = ast.unparse(tree)
        except SyntaxError:
            bindings.clear()
        result.append(source)
    return result


def transform_remove_empty_cells(cells: list[CodeCell]) -> list[CodeCell]:
    """
    Remove empty cells.
    """
    sources = [cell for cell in cells if cell.source.strip()]
    # Ensure there is at least one cell
    if not sources:
        return [CodeCell("")]
    return sources


def transform_strip_whitespace(sources: list[str]) -> list[str]:
    """
    Strip whitespace from the beginning and end of each cell.
    """
    return [source.strip() for source in sources]


def extract_inline_meta(script: str) -> tuple[str | None, str]:
    """
    Extract PEP 723 metadata from a Python source.

    Returns a tuple of the metadata comment and the remaining script.
    """
    if match := re.search(
        r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$",
        script,
    ):
        meta_comment = match.group(0)
        return meta_comment, script.replace(meta_comment, "").strip()
    return None, script


def build_metadata(
    old_metadata: str | None,
    extra_metadata: ExclamationMarkResult | None = None,
) -> str:
    """
    Build PEP 723 metadata, adding pip packages if found.

    Uses PyProjectReader utilities to parse existing metadata and properly
    merge dependencies.
    """
    from marimo._environments import script_metadata
    from marimo._utils.inline_script_metadata import PyProjectReader

    # If no exclamation mark processing happened or no packages found
    if not extra_metadata or not extra_metadata.pip_packages:
        return old_metadata or ""

    pip_packages = extra_metadata.pip_packages

    # Parse existing metadata if present
    if old_metadata:
        reader = PyProjectReader.from_script(old_metadata)
        existing_deps = reader.dependencies

        # Merge new pip packages with existing dependencies
        merged_deps = list(set(existing_deps + pip_packages))

        # Update the project dict with merged dependencies
        project = reader.project.copy()
        project["dependencies"] = merged_deps
    else:
        # Create new project dict
        project = {"dependencies": pip_packages}

    # Convert project dict to PEP 723 format using utility
    return script_metadata.dumps(project)


def _transform_sources(
    sources: list[str],
    metadata: list[dict[str, Any]],
    hide_flags: list[bool],
    raw_sources: dict[int, str],
) -> tuple[list[CodeCell], ExclamationMarkResult | None]:
    """
    Process raw sources and metadata into finalized cells.

    This pipeline runs in three stages:
    1. Source-only transforms (e.g., stripping whitespace, handling magics)
    2. A one-time binding of sources and metadata.
    3. Cell-level transforms (e.g., inserting imports, removing empty cells)

    After this step, cells are ready for execution or rendering.

    Returns:
        A tuple of (cells, exclamation_metadata) where exclamation_metadata
        contains pip packages and subprocess import information.
    """
    from marimo._convert.common.comment_preserver import CommentPreserver

    logger = logging.getLogger(__name__)

    # Define transforms that don't need comment preservation
    simple_transforms = [
        transform_strip_whitespace,
        transform_magic_commands,
    ]

    # Define transforms that should preserve comments (excluding exclamation_mark)
    comment_preserving_transforms = [
        transform_remove_duplicate_imports,
        transform_fixup_multiple_definitions,
        transform_duplicate_definitions,
    ]

    _REPORT_URL = "https://github.com/marimo-team/marimo/issues"

    def _run_transform(
        name: str,
        fn: Callable[[list[str]], list[str]],
        sources: list[str],
    ) -> list[str]:
        try:
            new_sources = fn(sources)
        except Exception:
            logger.warning(
                "Notebook conversion transform '%s' failed; "
                "skipping this optimization. "
                "Please report this at %s",
                name,
                _REPORT_URL,
                exc_info=True,
            )
            return sources

        if len(new_sources) != len(sources):
            logger.warning(
                "Notebook conversion transform '%s' changed cell count "
                "(%d -> %d); skipping this optimization. "
                "Please report this at %s",
                name,
                len(sources),
                len(new_sources),
                _REPORT_URL,
            )
            return sources

        return new_sources

    # Run simple transforms first (no comment preservation needed)
    for source_transform in simple_transforms:
        sources = _run_transform(
            source_transform.__name__, source_transform, sources
        )

    # Handle exclamation marks before the comment-preserving transforms.
    # `!`-command cells are invalid Python, and several of the downstream
    # transforms (notably `transform_fixup_multiple_definitions`) compile the
    # whole notebook at once and bail out entirely on a SyntaxError. Rewriting
    # `!` commands into valid Python first keeps those optimizations enabled
    # for the rest of the notebook. Handled specially since it returns an
    # ExclamationMarkResult carrying pip-package/subprocess metadata.
    exclamation_result = transform_exclamation_mark(sources)
    sources = exclamation_result.transformed_sources
    exclamation_metadata = exclamation_result

    # Create comment preserver from the simplified sources
    comment_preserver = CommentPreserver(sources)

    # Run comment-preserving transforms
    for base_transform in comment_preserving_transforms:
        transform = comment_preserver(base_transform)
        sources = _run_transform(base_transform.__name__, transform, sources)

    for index, raw in raw_sources.items():
        sources[index] = "\n".join(f"# {line}" for line in raw.splitlines())

    cells = bind_cell_metadata(sources, metadata, hide_flags)

    # may change cell count
    cells = transform_add_subprocess_import(cells, exclamation_metadata)
    cells = transform_add_marimo_import(cells)
    cells = transform_remove_empty_cells(cells)

    return cells, exclamation_metadata


def convert_from_ipynb_to_notebook_ir(
    raw_notebook: str,
) -> NotebookSerializationV1:
    """
    Convert a raw notebook to a NotebookSerializationV1 object.
    """
    notebook = json.loads(raw_notebook)

    # Extract notebook-level marimo metadata if present
    notebook_metadata = notebook.get("metadata", {})
    marimo_nb_meta = notebook_metadata.get("marimo", {})
    app_config = marimo_nb_meta.get("app_config", {})
    stored_header = marimo_nb_meta.get("header")

    sources: list[str] = []
    raw_sources: dict[int, str] = {}
    metadata: list[dict[str, Any]] = []
    hide_flags: list[bool] = []
    inline_meta: str | None = None

    for cell in notebook["cells"]:
        source = (
            "".join(cell["source"])
            if isinstance(cell["source"], list)
            else cell["source"]
        )
        is_markdown: bool = cell["cell_type"] == "markdown"
        if is_markdown:
            source = _strip_paragraph_tags(source)
            cell_meta = cell.get("metadata", {})
            md_prefix = cell_meta.get("marimo", {}).get(
                "md_prefix", DEFAULT_MARKDOWN_PREFIX
            )
            source = markdown_to_marimo(source, prefix=md_prefix)
        elif cell["cell_type"] == "code" and inline_meta is None:
            # Eagerly find PEP 723 metadata, first match wins
            inline_meta, source = extract_inline_meta(source)

        if source:
            if cell["cell_type"] == "raw":
                # Keep the cell's position without tokenizing raw text as Python.
                raw_sources[len(sources)] = source
                source = ""
            sources.append(source)
            metadata.append(cell.get("metadata", {}))
            hide_flags.append(is_markdown)

    transformed_cells, extra_metadata = _transform_sources(
        sources, metadata, hide_flags, raw_sources
    )

    # Use stored header if available, otherwise build from inline_meta
    # stored_header takes precedence when present (even if empty string)
    if stored_header is not None:
        header_value = stored_header
    else:
        header_value = build_metadata(inline_meta, extra_metadata)

    return NotebookSerializationV1(
        app=AppInstantiation(options=app_config),
        header=Header(value=header_value),
        cells=[
            CellDef(
                code=cell.source,
                name=cell.name,
                options=cell.config.asdict(),
            )
            for cell in transformed_cells
        ],
    )
