# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import re

from markdown import Extension, Markdown, preprocessors  # type: ignore
from markdown.blockprocessors import HRProcessor  # type: ignore

# Python-Markdown accepts "1." markers, but not "1)".
_LIST_MARKER = re.compile(r"^\s*([0-9]+\.|[-*+])\s+")


class ProtectDisplayMathPreprocessor(preprocessors.Preprocessor):  # type: ignore[misc]
    """Keep list-like lines in a complete display equation away from list parsers."""

    def run(self, lines: list[str]) -> list[str]:
        if not any("$$" in line for line in lines):
            return lines

        result: list[str] = []
        start: int | None = None
        for line in lines:
            result.append(line)
            stripped = line.strip()
            if not stripped or stripped.count("$$") > 1:
                # Never pair an unmatched opener with a later paragraph or formula.
                start = None
            elif start is not None and stripped.endswith("$$"):
                if any(
                    _LIST_MARKER.match(part) for part in result[start + 1 :]
                ):
                    result[start:] = [self._protect(result[start:])]
                start = None
            elif "$$" in stripped:
                content = _LIST_MARKER.sub("", stripped)
                start = len(result) - 1 if content.startswith("$$") else None
        return result

    def _protect(self, lines: list[str]) -> str:
        # Preserve the enclosing list's indentation. Stash only the line
        # breaks so Markdown still escapes all user-authored content.
        indent = lines[0][: len(lines[0]) - len(lines[0].lstrip())]
        newline = self.md.htmlStash.store("\n")
        return indent + newline.join(
            line.removeprefix(indent) for line in lines
        )


class DisplayMathPreprocessor(preprocessors.Preprocessor):  # type: ignore[misc]
    """
    Ensures $$...$$ display math blocks are surrounded by blank lines.

    The pymdownx.arithmatex block processor requires $$...$$ to be in its
    own markdown "block" (between blank lines) to recognize it as display
    math. Without blank lines, it either produces nested tags with inline
    delimiters or fails entirely.

    This preprocessor inserts blank lines around $$...$$ blocks so that
    arithmatex always processes them as display math.
    """

    # Single-line display math: $$...$$  on its own line
    SINGLE_LINE_PATTERN = re.compile(r"^\s*\$\$(.+)\$\$\s*$")

    # Opening or closing $$ on its own line
    DOLLAR_DOLLAR_PATTERN = re.compile(r"^\s*\$\$\s*$")

    # Matches inline RST math role: :math:`...`
    INLINE_MATH_ROLE_PATTERN = re.compile(r"(?<!`):math:`([^`\n]+)`")
    # Matches role variant with embedded HTML code tag: :math:<code>...</code>
    INLINE_MATH_ROLE_HTML_CODE_PATTERN = re.compile(
        r":math:\s*<code>(.+?)</code>",
        re.DOTALL,
    )
    # Matches display bracket delimiters: \[...\]
    DISPLAY_BRACKET_PATTERN = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
    # Matches inline paren delimiters: \(...\)
    INLINE_PAREN_PATTERN = re.compile(r"\\\((.+?)\\\)", re.DOTALL)

    def __init__(self, md: Markdown) -> None:
        super().__init__(md)

    def run(self, lines: list[str]) -> list[str]:
        """Normalize math syntaxes before markdown parsing.

        This keeps legacy/reStructuredText math forms renderable by arithmatex
        and preserves the existing $$ block-spacing fix from #8348.
        """
        text = "\n".join(lines)
        if not self._contains_math_syntax(text):
            return lines

        text = self._normalize_math_syntax(text)
        return self._normalize_display_math_spacing(text.split("\n"))

    def _contains_math_syntax(self, text: str) -> bool:
        return (
            "$$" in text
            or ".. math::" in text
            or ":math:`" in text
            or ":math:<code>" in text
            or "\\(" in text
            or "\\[" in text
        )

    def _normalize_math_syntax(self, text: str) -> str:
        r"""Convert supported math delimiters in non-inline-code regions.

        Supported conversions:
        - `:math:` inline roles and `:math:<code>` HTML variants -> `$...$`
        - `.. math::` blocks -> `$$...$$`
        - `\(...\)` -> `$...$`
        - `\[...\]` -> `$$...$$`
        """
        converted_segments: list[str] = []
        for segment, is_inline_code in self._split_by_inline_code(text):
            if is_inline_code:
                converted_segments.append(segment)
                continue

            segment = self.INLINE_MATH_ROLE_PATTERN.sub(
                lambda match: f"${match.group(1).strip()}$",
                segment,
            )
            segment = self.INLINE_MATH_ROLE_HTML_CODE_PATTERN.sub(
                lambda match: f"${match.group(1).strip()}$",
                segment,
            )
            segment = self._convert_rst_math_blocks(segment)
            segment = self.DISPLAY_BRACKET_PATTERN.sub(
                lambda match: self._to_display_math(match.group(1)),
                segment,
            )
            segment = self.INLINE_PAREN_PATTERN.sub(
                lambda match: f"${match.group(1).strip()}$",
                segment,
            )
            converted_segments.append(segment)

        return "".join(converted_segments)

    def _normalize_display_math_spacing(self, lines: list[str]) -> list[str]:
        lines = self._reindent_list_continuations(lines)

        result: list[str] = []
        i = 0
        in_multiline = False

        while i < len(lines):
            line = lines[i]

            if in_multiline:
                # Looking for closing $$
                if self.DOLLAR_DOLLAR_PATTERN.match(line):
                    result.append(line)
                    # Add blank line after closing $$ if next line is non-empty
                    if i + 1 < len(lines) and lines[i + 1].strip() != "":
                        result.append("")
                    in_multiline = False
                else:
                    result.append(line)
            elif self.SINGLE_LINE_PATTERN.match(line):
                # Single-line $$...$$ — add blank lines around it
                if result and result[-1].strip() != "":
                    result.append("")
                result.append(line)
                if i + 1 < len(lines) and lines[i + 1].strip() != "":
                    result.append("")
            elif self.DOLLAR_DOLLAR_PATTERN.match(line):
                # Opening $$ of a multi-line block
                if result and result[-1].strip() != "":
                    result.append("")
                result.append(line)
                in_multiline = True
            else:
                result.append(line)

            i += 1

        return result

    def _reindent_list_continuations(self, lines: list[str]) -> list[str]:
        """Keep list continuations inside the item after adding blank lines.

        Python-Markdown requires loose list content to use `tab_length`
        indentation, even when the list marker is narrower.
        """
        result = list(lines)
        n = len(result)
        i = 0
        while i < n:
            line = result[i]
            if not line.strip() or self._count_indent(line) == 0:
                i += 1
                continue

            start = i
            in_dollar_block = False
            while i < n:
                current = result[i]
                if not current.strip():
                    # Keep blank lines inside a math block in the same run.
                    if not in_dollar_block:
                        break
                elif self._count_indent(current) == 0:
                    break
                elif self.DOLLAR_DOLLAR_PATTERN.match(current):
                    in_dollar_block = not in_dollar_block
                i += 1
            end = i

            preceding = result[start - 1] if start > 0 else ""
            if _LIST_MARKER.match(
                preceding
            ) and not HRProcessor.SEARCH_RE.fullmatch(preceding):
                self._pad_math_segments(result, start, end, self.md.tab_length)

        return result

    def _pad_math_segments(
        self, result: list[str], start: int, end: int, tab_length: int
    ) -> None:
        """Pad each block separately so deeper math keeps its indentation."""
        j = start
        while j < end:
            seg_start = j
            if self.SINGLE_LINE_PATTERN.match(result[j]):
                j += 1
            elif self.DOLLAR_DOLLAR_PATTERN.match(result[j]):
                j += 1
                while j < end and not self.DOLLAR_DOLLAR_PATTERN.match(
                    result[j]
                ):
                    j += 1
                if j < end:
                    j += 1  # include the closing "$$" line
            else:
                while j < end and not (
                    self.SINGLE_LINE_PATTERN.match(result[j])
                    or self.DOLLAR_DOLLAR_PATTERN.match(result[j])
                ):
                    j += 1
                if seg_start == start:
                    # Leading prose stays in the list marker's paragraph.
                    continue

            segment = result[seg_start:j]
            min_indent = min(
                (
                    self._count_indent(line_)
                    for line_ in segment
                    if line_.strip()
                ),
                default=0,
            )
            if 0 < min_indent < tab_length:
                padding = " " * (tab_length - min_indent)
                result[seg_start:j] = [
                    padding + line_ if line_.strip() else line_
                    for line_ in segment
                ]

    def _split_by_inline_code(self, text: str) -> list[tuple[str, bool]]:
        """Split text into inline-code and non-code segments.

        We skip normalization in inline code segments so examples such as
        ```:math:`x``` remain literal.
        """
        segments: list[tuple[str, bool]] = []
        current: list[str] = []
        i = 0
        in_code = False
        delimiter = ""

        while i < len(text):
            char = text[i]
            if char == "`":
                # Keep ``:math:`...``` as a role token; its backticks are not
                # markdown inline-code delimiters.
                if not in_code and text[max(0, i - 6) : i] == ":math:":
                    role_end = text.find("`", i + 1)
                    if role_end != -1:
                        current.append(text[i : role_end + 1])
                        i = role_end + 1
                        continue

                j = i
                while j < len(text) and text[j] == "`":
                    j += 1
                ticks = text[i:j]

                if in_code and ticks == delimiter:
                    current.append(ticks)
                    segments.append(("".join(current), True))
                    current = []
                    in_code = False
                    delimiter = ""
                    i = j
                    continue

                if not in_code:
                    if current:
                        segments.append(("".join(current), False))
                        current = []
                    in_code = True
                    delimiter = ticks
                    current.append(ticks)
                    i = j
                    continue

            current.append(char)
            i += 1

        if current:
            segments.append(("".join(current), in_code))
        return segments

    def _convert_rst_math_blocks(self, text: str) -> str:
        """Convert `.. math::` directives to markdown display math blocks.

        Handles inline and multiline directive bodies, optional directive
        options, and a permissive unindented LaTeX continuation case used in
        third-party docstrings.
        """
        lines = text.splitlines()
        if not lines:
            return text

        output: list[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            # Matches RST math directive lines: ".. math:: ..."
            directive_match = re.match(r"^([ \t]*)\.\.\s+math::(.*)$", line)
            if directive_match is None:
                output.append(line)
                i += 1
                continue

            inline_math = directive_match.group(2).strip()
            base_indent = self._count_indent(line)
            i += 1

            block_lines: list[str] = []
            consume_unindented_block = bool(
                inline_math and "\\begin" in inline_math
            )
            if inline_math:
                block_lines.append(inline_math)
            else:
                while i < len(lines):
                    current_line = lines[i]
                    if not current_line.strip():
                        i += 1
                        continue

                    is_option_line = self._count_indent(
                        current_line
                    ) > base_indent and current_line.strip().startswith(":")
                    if is_option_line:
                        i += 1
                        continue
                    break

                if i < len(lines):
                    next_line = lines[i]
                    consume_unindented_block = (
                        bool(next_line.strip())
                        and self._count_indent(next_line) <= base_indent
                        and next_line.lstrip().startswith("\\")
                    )

            if consume_unindented_block:
                while i < len(lines) and lines[i].strip():
                    block_lines.append(lines[i])
                    i += 1
            else:
                while i < len(lines):
                    current_line = lines[i]
                    if not current_line.strip():
                        block_lines.append("")
                        i += 1
                        continue
                    if self._count_indent(current_line) <= base_indent:
                        break
                    block_lines.append(current_line)
                    i += 1

            if not any(math_line.strip() for math_line in block_lines):
                output.append(line)
                continue

            min_indent = min(
                self._count_indent(math_line)
                for math_line in block_lines
                if math_line.strip()
            )
            dedented_lines: list[str] = []
            for math_line in block_lines:
                if not math_line:
                    dedented_lines.append("")
                    continue
                strip_chars = min(min_indent, self._count_indent(math_line))
                dedented_lines.append(math_line[strip_chars:])

            math_body = "\n".join(dedented_lines).strip("\n")
            output.extend(("$$", math_body, "$$"))

        normalized = "\n".join(output)
        if text.endswith("\n"):
            normalized += "\n"
        return normalized

    def _count_indent(self, line: str) -> int:
        # Matches leading whitespace used to compute visual indentation.
        match = re.match(r"^[ \t]*", line)
        return len(match.group(0).expandtabs(4)) if match else 0

    def _to_display_math(self, math: str) -> str:
        math = math.strip()
        if not math:
            return ""
        return f"\n\n$$\n{math}\n$$\n\n"


class DisplayMathExtension(Extension):  # type: ignore[misc]
    """
    Extension to ensure $$...$$ display math renders correctly
    without requiring surrounding blank lines.
    """

    def extendMarkdown(self, md: Markdown) -> None:
        # After fenced code (25), before list indentation (23) and lists (22).
        md.preprocessors.register(
            ProtectDisplayMathPreprocessor(md), "protect_display_math", 24
        )
        # Only add surrounding blank lines once list indentation is settled.
        md.preprocessors.register(
            DisplayMathPreprocessor(md), "display_math_preproc", 21
        )
