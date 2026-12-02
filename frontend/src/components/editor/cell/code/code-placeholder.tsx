/* Copyright 2026 Marimo. All rights reserved. */
import "./code-placeholder.css";
import { type CSSProperties, useMemo } from "react";
import { parseCellCode } from "@/core/codemirror/language/cell-code";
import { cn } from "@/utils/cn";

interface CodePlaceholderProps {
  code: string;
  className?: string;
}

// Rendering every line of every offscreen cell is unbounded work. The rest of a
// long cell is a spacer, so the layout still matches the editor.
const MAX_RENDERED_LINES = 200;

export const CodePlaceholder = ({ code, className }: CodePlaceholderProps) => {
  const { text, gutterDigits, hiddenLines } = useMemo(() => {
    const { text: fullText } = parseCellCode(code);
    const lines = fullText.split("\n");
    const text = lines.slice(0, MAX_RENDERED_LINES).join("\n");
    const hiddenLines = Math.max(0, lines.length - MAX_RENDERED_LINES);
    return {
      text,
      gutterDigits: String(lines.length).length,
      hiddenLines,
    };
  }, [code]);
  return (
    <div
      className={cn("cm", "mo-code-placeholder", className)}
      data-testid="cell-editor-placeholder"
      style={
        {
          "--mo-gutter-digits": gutterDigits,
          "--mo-hidden-lines": hiddenLines,
        } as CSSProperties
      }
    >
      {text}
      {/* A final newline needs a following character to occupy its own line. */}
      {(!text || text.endsWith("\n")) && "\u200b"}
      {hiddenLines > 0 && <div className="mo-code-placeholder-rest" />}
    </div>
  );
};
