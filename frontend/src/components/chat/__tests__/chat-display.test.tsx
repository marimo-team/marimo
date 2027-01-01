/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen } from "@testing-library/react";
import type { ToolUIPart, UIMessage } from "ai";
import { describe, expect, it, vi } from "vitest";
import { getAnswerText, renderUIMessage } from "../chat-display";

vi.mock("../../markdown/markdown-renderer", () => ({
  MarkdownRenderer: ({ content }: { content: string }) => <p>{content}</p>,
}));

const tool = (
  name = "edit_notebook_tool",
  state: ToolUIPart["state"] = "output-available",
): ToolUIPart =>
  ({
    type: `tool-${name}`,
    toolCallId: crypto.randomUUID(),
    state,
    input: {},
    output: {},
    approval: state === "approval-requested" ? { id: "approval" } : undefined,
  }) as ToolUIPart;

const reasoning = (text: string): UIMessage["parts"][number] => ({
  type: "reasoning",
  text,
  state: "done",
});

function turn(
  parts: UIMessage["parts"],
  {
    isActive = false,
    metadata,
  }: { isActive?: boolean; metadata?: Record<string, number | boolean> } = {},
) {
  return renderUIMessage({
    message: { id: "message", role: "assistant", parts, metadata },
    isLast: true,
    isActive,
    addToolApprovalResponse: vi.fn(),
  });
}

function show(...args: Parameters<typeof turn>) {
  return render(turn(...args));
}

describe("assistant turn rendering", () => {
  it("folds interleaved reasoning and tools without hiding assistant text", () => {
    show([
      reasoning("Plan the cells"),
      tool("get_lightweight_cell_map"),
      { type: "step-start" },
      { type: "text", text: "Adding the function now." },
      reasoning("Write fib"),
      tool(),
      { type: "text", text: "Added `fib`." },
    ]);

    const summary = screen.getByRole("button", {
      name: "Worked through 2 steps",
    });
    expect(summary.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Adding the function now.")).toBeTruthy();
    expect(screen.getByText("Added `fib`.")).toBeTruthy();
    expect(screen.queryByText("Plan the cells")).toBeNull();

    fireEvent.click(summary);
    expect(screen.getByText("Plan the cells")).toBeTruthy();
    expect(screen.getByText("Adding the function now.")).toBeTruthy();
    expect(screen.getByText("Read notebook")).toBeTruthy();
    expect(screen.getByText("Edited notebook")).toBeTruthy();
  });

  it("reports how long the turn took", () => {
    const view = show([tool(), { type: "text", text: "Done." }], {
      metadata: { startedAt: 0, finishedAt: 65_000 },
    });
    expect(
      screen.getByRole("button", { name: "Worked for 1m 5s" }),
    ).toBeTruthy();
    view.unmount();

    show([reasoning("Hmm"), { type: "text", text: "Hi." }], {
      metadata: { startedAt: 0, finishedAt: 8_000 },
    });
    expect(screen.getByRole("button", { name: "Thought for 8s" })).toBeTruthy();
  });

  it("updates one collapsed status row as reasoning, tools, and the answer stream", () => {
    const plan = reasoning("Plan");
    const view = show([plan], { isActive: true });
    const summary = screen.getByRole("button", { name: "Thinking…" });
    expect(summary.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Plan")).toBeNull();

    view.rerender(
      turn([plan, tool("get_lightweight_cell_map", "input-available")], {
        isActive: true,
      }),
    );
    expect(screen.getByRole("button", { name: "Reading notebook…" })).toBe(
      summary,
    );
    expect(screen.queryByText("Reading notebook")).toBeNull();

    view.rerender(
      turn(
        [
          plan,
          tool("get_lightweight_cell_map"),
          { type: "text", text: "Here is" },
        ],
        { isActive: true },
      ),
    );
    expect(summary.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("Here is")).toBeTruthy();
  });

  it("keeps streamed content mounted when a later tool starts", () => {
    const parts: UIMessage["parts"] = [
      reasoning("Plan"),
      { type: "text", text: "Here is the chart." },
      { type: "file", url: "/chart.png", mediaType: "image/png" },
      {
        type: "source-url",
        sourceId: "data",
        url: "https://example.com",
        title: "Source",
      },
    ];
    const view = show(parts, { isActive: true });
    const text = screen.getByText("Here is the chart.");
    const image = screen.getByRole("img");
    const source = screen.getByRole("link", { name: /Source/ });

    view.rerender(
      turn([...parts, tool("lint_notebook", "input-streaming")], {
        isActive: true,
      }),
    );
    expect(screen.getByRole("status").textContent).toBe("Linting notebook…");
    expect(screen.getByText("Here is the chart.")).toBe(text);
    expect(screen.getByRole("img")).toBe(image);
    expect(screen.getByRole("link", { name: /Source/ })).toBe(source);
  });

  it("keeps a manually expanded turn open through completion", () => {
    const plan = reasoning("Plan");
    const view = show([plan], { isActive: true });
    fireEvent.click(screen.getByRole("button"));
    expect(screen.getByText("Plan")).toBeTruthy();

    view.rerender(turn([plan, tool(), { type: "text", text: "Done." }]));
    const summary = screen.getByRole("button", {
      name: "Worked through 1 step",
    });
    expect(summary.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Edited notebook")).toBeTruthy();
    expect(screen.getByText("Done.")).toBeTruthy();
  });

  it("shows failures alongside the active tool until the turn finishes", () => {
    show(
      [
        tool("lint_notebook", "output-error"),
        {
          type: "dynamic-tool",
          toolName: "search_docs",
          toolCallId: "search",
          state: "input-available",
          input: {},
        },
      ],
      { isActive: true },
    );
    expect(screen.getByRole("status").textContent).toBe("Calling search_docs…");
    expect(
      screen
        .getByRole("button", { name: /1 failed/ })
        .getAttribute("aria-expanded"),
    ).toBe("false");
  });

  it("leaves a stopped turn open since there is no answer to read", () => {
    show([reasoning("Plan"), tool("edit_notebook_tool", "input-available")]);
    const summary = screen.getByRole("button", { name: "Stopped" });
    expect(summary.getAttribute("aria-expanded")).toBe("true");
  });

  it("labels a stopped turn even without pending tools", () => {
    show([reasoning("Plan"), { type: "text", text: "Partial" }], {
      metadata: { startedAt: 0, finishedAt: 3_000, stopped: true },
    });
    expect(
      screen.getByRole("button", { name: "Stopped after 3s" }),
    ).toBeTruthy();
  });

  it("flags failed steps in the summary", () => {
    show([
      tool("lint_notebook", "output-error"),
      { type: "text", text: "Hm." },
    ]);
    expect(screen.getByRole("button", { name: /1 failed/ })).toBeTruthy();
  });

  it("shows a thinking indicator before any content arrives", () => {
    show([reasoning("")], { isActive: true });
    expect(screen.getByRole("status").textContent).toBe("Thinking…");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("keeps pending approvals, and the text explaining them, outside the block", () => {
    show([
      reasoning("Needs approval"),
      { type: "text", text: "I'll run a query." },
      tool("run_query", "approval-requested"),
    ]);
    expect(screen.getByText("I'll run a query.")).toBeTruthy();
    expect(screen.getByRole("alertdialog", { name: /run_query/ })).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Thought process" }),
    ).toBeTruthy();
  });

  it.each([
    { approved: false, status: "Thinking…", step: "Denied" },
    { approved: true, status: "Running code…", step: "Running code" },
  ])(
    "reflects approved=$approved before the tool result arrives",
    ({ approved, status, step }) => {
      show(
        [
          {
            type: "tool-execute_code",
            toolCallId: "call",
            state: "approval-responded",
            input: { code: "print(1)" },
            approval: { id: "approval", approved },
          },
        ],
        { isActive: true },
      );
      expect(screen.getByRole("status").textContent).toBe(status);
      fireEvent.click(screen.getByRole("button", { name: status }));
      expect(screen.getByText(step)).toBeTruthy();
    },
  );

  it("renders plain answers without an activity block", () => {
    show([{ type: "text", text: "Hello!" }]);
    expect(screen.getByText("Hello!")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("getAnswerText", () => {
  it("copies just the final answer after the last tool call", () => {
    const message: UIMessage = {
      id: "m",
      role: "assistant",
      parts: [
        { type: "text", text: "Adding the function now." },
        tool(),
        { type: "text", text: "Added `fib`." },
      ],
    };
    expect(getAnswerText(message)).toBe("Added `fib`.");
  });

  it("falls back to the narration when there is no answer", () => {
    const message: UIMessage = {
      id: "m",
      role: "assistant",
      parts: [{ type: "text", text: "Starting." }, tool()],
    };
    expect(getAnswerText(message)).toBe("Starting.");
  });
});
