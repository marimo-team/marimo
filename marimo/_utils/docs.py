# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import re
from textwrap import dedent
from typing import TYPE_CHECKING

from marimo._runtime.patches import patch_jedi_parameter_completion

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


def _fill_missing_param_types(
    table: list[tuple[str, str, str]],
    param_types: Mapping[str, str] | None,
) -> None:
    """Fill empty type cells from signature annotations."""
    if not param_types:
        return
    for index, (name, arg_type, description) in enumerate(table):
        if arg_type:
            continue
        # Varargs rows are stored as `*args`/`**kwargs`, but signatures report
        # them as `args`/`kwargs`, so strip leading stars before matching.
        lookup = name.lstrip("*")
        if lookup in param_types:
            table[index] = (name, param_types[lookup], description)


_SECTION_HEADERS = {
    "Args:": "args",
    "Attributes:": "attributes",
    "Return:": "returns",
    "Returns:": "returns",
    "Raises:": "raises",
    "Example:": "examples",
    "Examples:": "examples",
}
_ARG_OR_ATTRIBUTE_ROW = re.compile(r"^(\*{0,2}\w+)(?:\s*\(([^)]+)\))?:\s*(.*)")


def _google_docstring_lines(docstring: str) -> Iterator[tuple[str, str]]:
    lines = docstring.splitlines()
    if len(lines) > 1:
        tail = dedent("\n".join(lines[1:]))
        docstring = lines[0] + "\n" + tail

    section = "summary"
    for line in docstring.strip().splitlines():
        content = line[4:] if line.startswith("    ") else line.strip()
        header = _SECTION_HEADERS.get(content.rstrip())
        if header is not None:
            section = header
        else:
            yield section, content


def untyped_arg_names(docstring: str) -> set[str]:
    """Return names whose argument type is missing from the docstring."""
    if "Args:" not in docstring:
        return set()

    names: set[str] = set()
    for section, line in _google_docstring_lines(docstring):
        if section == "args":
            match = _ARG_OR_ATTRIBUTE_ROW.match(line)
            if match and match[2] is None:
                names.add(match[1].lstrip("*"))
    return names


def google_docstring_to_markdown(
    docstring: str,
    param_types: Mapping[str, str] | None = None,
) -> str:
    """
    Converts a Google-style docstring to a rough Markdown format.

    Args:
        docstring (str): The raw Google-style docstring.
        param_types (Mapping[str, str] | None): Optional parameter types from
            the function signature, used when the docstring omits inline types.

    Returns:
        str: A Markdown string that can be consumed by our doc-to-HTML converter.
    """
    if not docstring:
        return ""

    parsed_lines: list[str] = []
    arg_table: list[tuple[str, str, str]] = []
    attribute_table: list[tuple[str, str, str]] = []
    returns_table: list[tuple[str, str]] = []
    raises_table: list[tuple[str, str]] = []
    examples_lines: list[str] = []

    def _handle_arg_or_attribute(
        table: list[tuple[str, str, str]], stripped: str
    ) -> None:
        # Parse parameters, including varargs: "var_name", "*var_name", or "**var_name",
        # each optionally "(type)" and optionally ": description". This handles
        # typed and untyped params, with or without a description.
        match = _ARG_OR_ATTRIBUTE_ROW.match(stripped)
        if match:
            arg_name, arg_type, description = match.groups()
            table.append((arg_name, arg_type or "", description.strip()))
            return

        # Handle continuation lines
        if not table:
            return

        current_name, current_type, current_desc = table[-1]
        stripped_content = stripped.strip()

        # Handle bullet points
        if stripped_content.startswith("- "):
            bullet_content = stripped_content[2:]
            new_desc = (
                current_desc + "<br>- " + bullet_content
                if current_desc
                else "- " + bullet_content
            )
            table[-1] = (current_name, current_type, new_desc)
            return

        # Check if we're inside a code block
        if "```" in current_desc and not current_desc.rstrip().endswith("```"):
            table[-1] = (
                current_name,
                current_type,
                current_desc + "\n" + stripped_content,
            )
            return

        # Regular continuation - add space separator
        table[-1] = (
            current_name,
            current_type,
            current_desc + " " + stripped_content,
        )

    for section, stripped in _google_docstring_lines(docstring):
        if section == "examples":
            # Just capture all lines for examples block
            examples_lines.append(stripped)
            continue

        # If within Args:
        if section == "args":
            _handle_arg_or_attribute(arg_table, stripped)
            continue

        # If within Attributes:
        if section == "attributes":
            _handle_arg_or_attribute(attribute_table, stripped)
            continue

        # If within Returns:
        if section == "returns":
            # Typically: "    ReturnType: the big description"
            match = re.match(r"^([^:]+):\s*(.*)", stripped)
            if match:
                ret_type, description = match.groups()
                returns_table.append((ret_type.strip(), description.strip()))
            else:
                # Possibly just an indented line continuing
                if returns_table:
                    returns_table[-1] = (
                        returns_table[-1][0],
                        returns_table[-1][1] + " " + stripped.strip(),
                    )
            continue

        # If within Raises:
        if section == "raises":
            # Google style typically: "    ErrorType: explanation"
            match = re.match(r"^([^:]+):\s*(.*)", stripped)
            if match:
                err_type, explanation = match.groups()
                # We'll just turn it into a "# Raises" heading
                # and bullet lines for each raise
                raises_table.append((err_type.strip(), explanation.strip()))
            else:
                # Possibly just an indented line continuing
                if raises_table and raises_table[-1][1].startswith("- **"):
                    raises_table[-1] = (
                        raises_table[-1][0],
                        raises_table[-1][1] + " " + stripped.strip(),
                    )
            continue

        # Otherwise, treat it as summary or normal text
        parsed_lines.append(stripped)

    _fill_missing_param_types(arg_table, param_types)

    # Build final output
    output: list[str] = []
    if parsed_lines:
        output.append("# Summary")
        output.append("\n".join(parsed_lines).strip())

    if examples_lines:
        output.append("\n# Examples")
        output.append("\n".join(examples_lines))

    if arg_table:
        output.append("\n# Arguments")
        output.append("| Parameter | Type | Description |")
        output.append("|-----------|------|-------------|")
        for arg_name, arg_type, desc in arg_table:
            # Process code blocks in the description
            processed_desc = _process_code_block_content(desc.strip())
            output.append(
                f"| `{arg_name}` | `{arg_type}` | {processed_desc} |"
            )

    if attribute_table:
        output.append("\n# Attributes")
        output.append("| Attribute | Type | Description |")
        output.append("|-----------|------|-------------|")
        for arg_name, arg_type, desc in attribute_table:
            # Process code blocks in the description
            processed_desc = _process_code_block_content(desc.strip())
            output.append(
                f"| `{arg_name}` | `{arg_type}` | {processed_desc} |"
            )

    if returns_table:
        output.append("\n# Returns")
        output.append("| Type | Description |")
        output.append("|------|-------------|")
        for ret_type, desc in returns_table:
            output.append(f"| `{ret_type}` | {desc.strip()} |")

    if raises_table:
        output.append("\n# Raises")
        for err_type, explanation in raises_table:
            output.append(f"- **{err_type}**: {explanation.strip()}")

    return "\n".join(output)


# See https://github.com/python-lsp/docstring-to-markdown?tab=readme-ov-file#extensibility
class MarimoConverter:
    priority = 100

    def __init__(self) -> None:
        patch_jedi_parameter_completion()

    SECTION_HEADERS = ["Args", "Returns", "Raises", "Examples"]

    def convert(self, docstring: str) -> str:
        return google_docstring_to_markdown(docstring)

    def can_convert(self, docstring: str) -> bool:
        for section in self.SECTION_HEADERS:
            if re.search(rf"{section}:\n", docstring):
                return True

        return False


class MarkdownConverter:
    # Let structured docstring converters handle RST, NumPy, and Google
    # sections before preserving otherwise unrecognized Markdown verbatim.
    priority = 0

    def can_convert(self, docstring: str) -> bool:
        return (
            re.search(
                r"(?<![\\`])(`+)(?!`)(.+?)(?<!`)\1(?!`)",
                docstring,
                flags=re.DOTALL,
            )
            is not None
        )

    def convert(self, docstring: str) -> str:
        return docstring


def _process_code_block_content(description: str) -> str:
    """
    Process a description that may contain code blocks and convert them to HTML.

    Args:
        description (str): The description text that may contain ``` code blocks

    Returns:
        str: The description with code blocks converted to HTML <pre><code> tags
    """
    if "```" not in description:
        return description

    def replace_code_block(match: re.Match[str]) -> str:
        code_content = match.group(1).strip()
        code_content = code_content.removeprefix(
            "python\n"
        )  # Remove "python\n"

        return (
            f"<pre><code>{code_content.replace(chr(10), '<br>')}</code></pre>"
        )

    return re.sub(
        r"```(.*?)```", replace_code_block, description, flags=re.DOTALL
    )
