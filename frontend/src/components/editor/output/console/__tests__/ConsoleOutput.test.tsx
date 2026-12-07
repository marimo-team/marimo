/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createStore, Provider } from "jotai";
import { SetupMocks } from "@/__mocks__/common";
import { mockDocumentModel } from "@/__mocks__/document";
import { MockExecutions } from "@/__mocks__/executions";
import { MockRequestClient } from "@/__mocks__/requests";
import * as requests from "@/core/network/requests";
import { cellId } from "@/__tests__/branded";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { WithResponse } from "@/core/cells/types";
import { pendingPdbInputAtom } from "@/core/codemirror/cells/debugger-state";
import { DocumentProvider } from "@/core/notebook/document";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import type { OutputMessage } from "@/core/kernel/messages";
import { CONSOLE_CLEAR_DEBOUNCE_MS, ConsoleOutput } from "../ConsoleOutput";

SetupMocks.resizeObserver();

const store = createStore();
const { model } = mockDocumentModel(store, null);

const renderWithProvider = (ui: React.ReactElement) => {
  return render(
    <Provider store={store}>
      <DocumentProvider model={model}>
        <TooltipProvider>{ui}</TooltipProvider>
      </DocumentProvider>
    </Provider>,
  );
};

describe("ConsoleOutput integration", () => {
  const createOutput = (data: string, channel = "stdout"): OutputMessage => ({
    channel: channel as "stdout" | "stderr",
    mimetype: "text/plain",
    data,
    timestamp: 0,
  });

  const defaultProps = {
    cellId: cellId("cell-1"),
    cellName: "test_cell",
    consoleOutputs: [] as WithResponse<OutputMessage>[],
    stale: false,
    onSubmitDebugger: () => {
      // noop
    },
  };

  it("measures scrolling only when console content changes", () => {
    const outputs = [createOutput("hello")];
    const ui = (stale: boolean, consoleOutputs = outputs) => (
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              stale={stale}
              consoleOutputs={consoleOutputs}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>
    );
    const { rerender } = render(ui(false));
    const area = screen.getByTestId("console-output-area");
    const measure = vi.fn(() => 100);
    Object.defineProperty(area, "scrollHeight", {
      configurable: true,
      get: measure,
    });
    rerender(ui(true));
    expect(measure).not.toHaveBeenCalled();
    rerender(ui(true, [...outputs, createOutput("world")]));
    expect(measure).toHaveBeenCalled();
  });

  it("should render console output with clickable URLs", () => {
    const props = {
      ...defaultProps,
      consoleOutputs: [
        {
          ...createOutput("Check out https://marimo.io for more info"),
          response: undefined,
        },
      ],
    };

    renderWithProvider(<ConsoleOutput {...props} />);

    const link = screen.getByRole("link", { name: "https://marimo.io" });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute("href", "https://marimo.io");
  });
});

describe("ConsoleOutput pdb history", () => {
  const defaultProps = {
    cellId: cellId("cell-1"),
    cellName: "test_cell",
    consoleOutputs: [] as WithResponse<OutputMessage>[],
    stale: false,
    onSubmitDebugger: vi.fn(),
  };

  const stdinPrompt = (
    data: string,
    response?: string | null,
  ): WithResponse<OutputMessage> => ({
    channel: "stdin" as const,
    input_id: "prompt-1",
    mimetype: "text/plain",
    data,
    timestamp: 0,
    response,
  });

  it("answers the failed cell's debugger prompt by ID and allows a retry", () => {
    const client = MockRequestClient.create();
    client.sendPdbReply.mockRejectedValueOnce(new Error("disconnected"));
    const getter = vi
      .spyOn(requests, "getRequestClient")
      .mockReturnValue(client);
    try {
      store.set(pendingPdbInputAtom, {
        cellId: defaultProps.cellId,
        inputId: "prompt-1",
      });
      renderWithProvider(<ConsoleOutput {...defaultProps} />);
      const input = screen.getByTestId("console-input");
      for (let attempt = 0; attempt < 2; attempt++) {
        fireEvent.change(input, { target: { value: "where" } });
        fireEvent.keyDown(input, { key: "Enter" });
      }
      expect(client.sendPdbReply).toHaveBeenCalledTimes(2);
      expect(client.sendPdbReply).toHaveBeenLastCalledWith({
        cellId: defaultProps.cellId,
        inputId: "prompt-1",
        value: "where",
      });
      expect(defaultProps.onSubmitDebugger).not.toHaveBeenCalled();
    } finally {
      act(() => store.set(pendingPdbInputAtom, null));
      getter.mockRestore();
    }
  });

  it("should persist command history across StdInput remounts", () => {
    // Initial state: pdb prompt waiting for input
    const outputs1: WithResponse<OutputMessage>[] = [stdinPrompt("(Pdb) ")];

    const onSubmitDebugger = vi.fn();
    const { rerender } = renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={outputs1}
        onSubmitDebugger={onSubmitDebugger}
      />,
    );

    const input = screen.getByTestId("console-input");

    // Type "next" and submit
    fireEvent.change(input, { target: { value: "next" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onSubmitDebugger).toHaveBeenCalledWith("next", "prompt-1");

    // Simulate server response: old stdin gets a response, new stdin prompt appears
    const outputs2: WithResponse<OutputMessage>[] = [
      stdinPrompt("(Pdb) ", "next"),
      stdinPrompt("(Pdb) "),
    ];

    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={outputs2}
              onSubmitDebugger={onSubmitDebugger}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // New StdInput mounted — press ArrowUp to recall previous command
    const newInput = screen.getByTestId("console-input");
    fireEvent.keyDown(newInput, { key: "ArrowUp" });

    expect(newInput).toHaveValue("next");
  });

  it("submits passwords without making them available to input history", () => {
    const passwordPrompt: WithResponse<OutputMessage> = {
      ...stdinPrompt("Password: "),
      input_id: "password-1",
      mimetype: "text/password",
    };
    const onSubmitDebugger = vi.fn();
    const { rerender } = renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={[stdinPrompt("Name: ")]}
        onSubmitDebugger={onSubmitDebugger}
      />,
    );
    const nameInput = screen.getByTestId("console-input");
    fireEvent.change(nameInput, { target: { value: "marimo" } });
    fireEvent.keyDown(nameInput, { key: "Enter" });

    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={[stdinPrompt("Name: ", "marimo"), passwordPrompt]}
              onSubmitDebugger={onSubmitDebugger}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );
    const input = screen.getByTestId("console-input");
    expect(input).toHaveAttribute("type", "password");
    fireEvent.change(input, { target: { value: "getpass-regression-secret" } });
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input).toHaveValue("getpass-regression-secret");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveValue("getpass-regression-secret");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSubmitDebugger).toHaveBeenLastCalledWith(
      "getpass-regression-secret",
      passwordPrompt.input_id,
    );
    expect(input).toHaveValue("");

    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={[
                stdinPrompt("Name: ", "marimo"),
                { ...passwordPrompt, response: "" },
                stdinPrompt("Name: "),
              ]}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );
    const nextInput = screen.getByTestId("console-input");
    fireEvent.keyDown(nextInput, { key: "ArrowUp" });
    expect(nextInput).toHaveValue("marimo");
    fireEvent.keyDown(nextInput, { key: "ArrowDown" });
    expect(nextInput).toHaveValue("");
  });

  it("submits the visible input when its change has not reached React state", () => {
    const onSubmitDebugger = vi.fn();
    renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={[stdinPrompt("Name: ")]}
        onSubmitDebugger={onSubmitDebugger}
      />,
    );

    const input = screen.getByTestId<HTMLInputElement>("console-input");
    // Browser autofill or input events can precede the controlled-state update.
    input.value = "marimo";
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onSubmitDebugger).toHaveBeenCalledWith("marimo", "prompt-1");
  });

  it("should submit an empty string when Enter is pressed with no input", () => {
    // Many CLIs prompt "Press Enter to continue" and expect "" back.
    const onSubmitDebugger = vi.fn();
    const outputs: WithResponse<OutputMessage>[] = [
      stdinPrompt("Press Enter to continue: "),
    ];

    renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={outputs}
        onSubmitDebugger={onSubmitDebugger}
      />,
    );

    const input = screen.getByTestId("console-input");
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onSubmitDebugger).toHaveBeenCalledWith("", "prompt-1");
  });

  it("should not record empty submissions in input history", () => {
    const onSubmitDebugger = vi.fn();
    const outputs1: WithResponse<OutputMessage>[] = [stdinPrompt("(Pdb) ")];

    const { rerender } = renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={outputs1}
        onSubmitDebugger={onSubmitDebugger}
      />,
    );

    let input = screen.getByTestId("console-input");
    fireEvent.change(input, { target: { value: "step" } });
    fireEvent.keyDown(input, { key: "Enter" });

    const outputs2: WithResponse<OutputMessage>[] = [
      stdinPrompt("(Pdb) ", "step"),
      stdinPrompt("(Pdb) "),
    ];
    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={outputs2}
              onSubmitDebugger={onSubmitDebugger}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // Submit an empty value; this should NOT enter the history stack.
    input = screen.getByTestId("console-input");
    fireEvent.keyDown(input, { key: "Enter" });

    const outputs3: WithResponse<OutputMessage>[] = [
      stdinPrompt("(Pdb) ", "step"),
      stdinPrompt("(Pdb) ", ""),
      stdinPrompt("(Pdb) "),
    ];
    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={outputs3}
              onSubmitDebugger={onSubmitDebugger}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // ArrowUp should jump back to "step", skipping the empty submission.
    input = screen.getByTestId("console-input");
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input).toHaveValue("step");
  });

  it("should navigate through multiple history entries across remounts", () => {
    const onSubmitDebugger = vi.fn();

    // First prompt
    const outputs1: WithResponse<OutputMessage>[] = [stdinPrompt("(Pdb) ")];

    const { rerender } = renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={outputs1}
        onSubmitDebugger={onSubmitDebugger}
      />,
    );

    // Submit "step"
    let input = screen.getByTestId("console-input");
    fireEvent.change(input, { target: { value: "step" } });
    fireEvent.keyDown(input, { key: "Enter" });

    // Second prompt
    const outputs2: WithResponse<OutputMessage>[] = [
      stdinPrompt("(Pdb) ", "step"),
      stdinPrompt("(Pdb) "),
    ];

    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={outputs2}
              onSubmitDebugger={onSubmitDebugger}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // Submit "print(x)"
    input = screen.getByTestId("console-input");
    fireEvent.change(input, { target: { value: "print(x)" } });
    fireEvent.keyDown(input, { key: "Enter" });

    // Third prompt
    const outputs3: WithResponse<OutputMessage>[] = [
      stdinPrompt("(Pdb) ", "step"),
      stdinPrompt("(Pdb) ", "print(x)"),
      stdinPrompt("(Pdb) "),
    ];

    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput
              {...defaultProps}
              consoleOutputs={outputs3}
              onSubmitDebugger={onSubmitDebugger}
            />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // ArrowUp should show most recent command first
    input = screen.getByTestId("console-input");
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input).toHaveValue("print(x)");

    // ArrowUp again should show older command
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input).toHaveValue("step");

    // ArrowDown should go back to "print(x)"
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveValue("print(x)");

    // ArrowDown again should return to empty input
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveValue("");
  });

  it.each([
    [null, false],
    ["", true],
  ] as const)("renders a closed prompt with response %s", (response, empty) => {
    renderWithProvider(
      <ConsoleOutput
        {...defaultProps}
        consoleOutputs={[stdinPrompt("Press Enter to continue: ", response)]}
      />,
    );
    expect(screen.queryByTestId("console-input")).not.toBeInTheDocument();
    expect(screen.queryByText("(empty)") !== null).toBe(empty);
  });
});

describe("ConsoleOutput debounced clearing", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  const createOutput = (
    data: string,
    channel = "stdout",
  ): WithResponse<OutputMessage> => ({
    channel: channel as "stdout" | "stderr",
    mimetype: "text/plain",
    data,
    timestamp: 0,
    response: undefined,
  });

  const defaultProps = {
    cellId: cellId("cell-1"),
    cellName: "test_cell",
    consoleOutputs: [] as WithResponse<OutputMessage>[],
    stale: false,
    onSubmitDebugger: vi.fn(),
  };

  it("should keep old outputs visible when cleared, then show new outputs immediately", () => {
    const outputs1 = [createOutput("hello world")];

    const { rerender } = renderWithProvider(
      <ConsoleOutput {...defaultProps} consoleOutputs={outputs1} />,
    );

    // Old output is visible
    expect(screen.getByText("hello world")).toBeInTheDocument();

    // Clear outputs (simulates cell re-run)
    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput {...defaultProps} consoleOutputs={[]} />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // Old output should still be visible during debounce period
    expect(screen.getByText("hello world")).toBeInTheDocument();

    // New outputs arrive before debounce fires
    const outputs2 = [createOutput("new output")];
    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput {...defaultProps} consoleOutputs={outputs2} />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // New output should be shown immediately
    expect(screen.getByText("new output")).toBeInTheDocument();
    expect(screen.queryByText("hello world")).not.toBeInTheDocument();
  });

  it("should clear outputs after debounce period if no new outputs arrive", () => {
    const outputs1 = [createOutput("old output")];

    const { rerender } = renderWithProvider(
      <ConsoleOutput {...defaultProps} consoleOutputs={outputs1} />,
    );

    expect(screen.getByText("old output")).toBeInTheDocument();

    // Clear outputs
    rerender(
      <Provider store={store}>
        <DocumentProvider model={model}>
          <TooltipProvider>
            <ConsoleOutput {...defaultProps} consoleOutputs={[]} />
          </TooltipProvider>
        </DocumentProvider>
      </Provider>,
    );

    // Still visible during debounce
    expect(screen.getByText("old output")).toBeInTheDocument();

    // Advance past debounce period
    act(() => {
      vi.advanceTimersByTime(CONSOLE_CLEAR_DEBOUNCE_MS + 1);
    });

    // Now the output should be cleared
    expect(screen.queryByText("old output")).not.toBeInTheDocument();
  });

  it("clears restored outputs at once", () => {
    MockExecutions.seed(store, [
      MockExecutions.shown(
        "cell-1",
        { mimetype: "text/plain", data: "cached" },
        { run_id: null, runtime_id: null },
      ),
    ]);
    try {
      const { rerender } = renderWithProvider(
        <ConsoleOutput
          {...defaultProps}
          consoleOutputs={[createOutput("restored output")]}
        />,
      );
      expect(screen.getByText("restored output")).toBeInTheDocument();

      rerender(
        <Provider store={store}>
          <DocumentProvider model={model}>
            <TooltipProvider>
              <ConsoleOutput {...defaultProps} consoleOutputs={[]} />
            </TooltipProvider>
          </DocumentProvider>
        </Provider>,
      );
      expect(screen.queryByText("restored output")).not.toBeInTheDocument();
    } finally {
      store.set(activeNotebookReplicaAtom, null);
      store.set(activeNotebookFrameAtom, null);
    }
  });
});
