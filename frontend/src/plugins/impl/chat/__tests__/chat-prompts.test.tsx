/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import type { PopoverContent } from "@/components/ui/popover";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Chatbot } from "../chat-ui";

vi.mock("@/components/editor/ai/prompt-input", () => ({
  PromptInput: ({ value }: { value: string }) => (
    <textarea aria-label="Chat prompt" value={value} readOnly={true} />
  ),
}));

vi.mock("@/components/ui/popover", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("@/components/ui/popover")>();
  return {
    ...actual,
    // Keep the form mounted when the prompt menu takes focus so this tests
    // the prompt reset rather than the overlay's incidental unmount.
    PopoverContent: (props: ComponentProps<typeof PopoverContent>) => (
      <actual.PopoverContent
        {...props}
        onInteractOutside={(event) => event.preventDefault()}
      />
    ),
  };
});

function mountChat(overrides: Partial<ComponentProps<typeof Chatbot>>) {
  const host = document.createElement("div");
  const setValue = vi.fn();
  const view = render(
    <TooltipProvider>
      <Chatbot
        prompts={[]}
        config={{
          max_tokens: null,
          temperature: null,
          top_p: null,
          top_k: null,
          frequency_penalty: null,
          presence_penalty: null,
        }}
        showConfigurationControls={false}
        maxHeight={undefined}
        allowAttachments={false}
        disabled={false}
        value={[]}
        host={host}
        setValue={setValue}
        get_chat_history={vi.fn().mockResolvedValue({ messages: [] })}
        delete_chat_history={vi.fn()}
        delete_chat_message={vi.fn()}
        send_prompt={vi.fn()}
        cancel_prompt={vi.fn()}
        {...overrides}
      />
    </TooltipProvider>,
  );
  return { view, host, setValue };
}

describe("chat widget", () => {
  const originalScrollTo = HTMLElement.prototype.scrollTo;
  beforeAll(() => {
    HTMLElement.prototype.scrollTo = vi.fn();
  });
  afterAll(() => {
    HTMLElement.prototype.scrollTo = originalScrollTo;
  });

  it("keeps a read-only transcript accessible and disables edits", () => {
    mountChat({
      modelReadOnly: true,
      value: [
        {
          id: "a",
          role: "assistant",
          parts: [{ type: "text", text: "Saved answer" }],
        },
      ],
    });
    expect(screen.getByText("Saved answer").closest("[inert]")).toBeNull();
    expect(screen.getByLabelText("Delete message")).toBeDisabled();
    expect(screen.getByLabelText("Reset chat")).toBeDisabled();
    expect(
      screen.getByLabelText("Chat prompt").closest("form"),
    ).toHaveAttribute("inert");
  });

  it("renders another client's chunks before confirmation without writing history", async () => {
    const { host, setValue } = mountChat({ modelReadOnly: false });
    const chunk = (content: unknown, is_final = false, requestId = "remote") =>
      fireEvent(
        host,
        new CustomEvent("marimo-incoming-message", {
          detail: {
            message: {
              type: "stream_chunk",
              message_id: requestId,
              content,
              is_final,
            },
          },
        }),
      );
    act(() => {
      chunk({ type: "text-start", id: "t1" });
      chunk({ type: "text-start", id: "t1" }, false, "other");
      chunk({ type: "text-delta", id: "t1", delta: "Streaming answer" });
      chunk(
        { type: "text-delta", id: "t1", delta: "Other answer" },
        false,
        "other",
      );
    });
    expect(await screen.findByText("Streaming answer")).toBeVisible();
    act(() => {
      chunk({ type: "text-end", id: "t1" });
      chunk(null, true);
    });
    expect(screen.queryByText("Streaming answer")).not.toBeInTheDocument();
    expect(await screen.findByText("Other answer")).toBeVisible();
    expect(setValue).not.toHaveBeenCalled();
  });

  it("clears entered values and replaces the fields when selecting another prompt", async () => {
    const firstPrompt = "Tell {{name}} about {{topic}}";
    const secondPrompt = "Send {{name}} to {{destination}}";
    mountChat({ prompts: [firstPrompt, secondPrompt] });
    const promptMenu = screen.getByRole("button", { expanded: false });
    fireEvent.keyDown(promptMenu, { key: "ArrowDown" });
    fireEvent.click(await screen.findByRole("menuitem", { name: firstPrompt }));
    fireEvent.change(await screen.findByLabelText("name"), {
      target: { value: "Ada" },
    });
    fireEvent.change(screen.getByLabelText("topic"), {
      target: { value: "Python" },
    });
    expect(screen.getByRole("button", { name: "Submit" })).toBeEnabled();

    fireEvent.keyDown(promptMenu, { key: "ArrowDown" });
    fireEvent.click(
      await screen.findByRole("menuitem", { name: secondPrompt }),
    );

    expect(await screen.findByLabelText("destination")).toHaveValue("");
    expect(screen.getByLabelText("name")).toHaveValue("");
    expect(screen.queryByLabelText("topic")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Submit" })).toBeDisabled();
  });
});
