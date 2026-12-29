/* Copyright 2026 Marimo. All rights reserved. */

import type { ModelPost } from "@marimo-team/client/protocol";
import {
  Chat,
  type ChatChunk,
  type ChatEvent,
} from "@marimo-team/client/widgets/chat";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ChatAddToolApproveResponseFunction, UIMessage } from "ai";
import { Provider } from "jotai";
import { assert, beforeAll, expect, it, onTestFinished, vi } from "vitest";
import { acceptedWrite, mockModel } from "@/__mocks__/model";
import { TooltipProvider } from "@/components/ui/tooltip";
import { activeNotebookReplicaAtom } from "@/core/session/active-notebook";
import { ChatPlugin } from "../ChatPlugin";
import { toChatValue } from "../types";

it("normalizes undefined SDK fields to JSON before validation", () => {
  const { messages } = toChatValue([
    {
      id: "reply",
      role: "assistant",
      parts: [],
      metadata: {
        optional: undefined,
        nested: [undefined, { extra: undefined }],
      },
    },
  ]);
  expect(messages[0].metadata).toStrictEqual({ nested: [null, {}] });
});

vi.mock("@/components/editor/ai/prompt-input", () => ({
  PromptInput: ({
    value,
    onChange,
  }: {
    value: string;
    onChange: (value: string) => void;
  }) => (
    <textarea
      aria-label="Prompt"
      value={value}
      onChange={(e) => onChange(e.target.value)}
    />
  ),
}));
vi.mock("@/components/chat/chat-display", () => ({
  renderUIMessage: ({
    message,
    addToolApprovalResponse,
  }: {
    message: UIMessage;
    addToolApprovalResponse?: ChatAddToolApproveResponseFunction;
  }) => {
    const part = message.parts.at(-1);
    if (part?.type === "tool-weather" && part.state === "approval-requested") {
      return (
        <button
          type="button"
          onClick={() =>
            void addToolApprovalResponse?.({
              id: part.approval.id,
              approved: true,
            })
          }
        >
          Approve
        </button>
      );
    }
    return message.parts
      .map((part) => ("text" in part ? part.text : ""))
      .join("");
  },
}));

beforeAll(async () => {
  // Load the lazy view outside the first prompt assertion's timeout.
  await import("../chat-ui");
});

function setup() {
  const original = HTMLElement.prototype.scrollTo;
  HTMLElement.prototype.scrollTo = vi.fn();
  onTestFinished(() => {
    HTMLElement.prototype.scrollTo = original;
  });
  const config = {
    max_tokens: 100,
    temperature: 1,
    top_p: 1,
    top_k: 40,
    frequency_penalty: 0,
    presence_penalty: 0,
  };
  const model = mockModel({
    id: "chat",
    contract: Chat.id,
    config: {
      label: null,
      config,
      "show-configuration-controls": false,
      "allow-attachments": false,
    },
    state: { value: { messages: [] } },
  });
  const listeners = new Set<(post: ModelPost) => void>();
  model.store.set(model.replica.notebookAtom, {
    ...model.store.get(model.replica.notebookAtom)!,
    operations: ["model.write", "model.call"],
  });
  model.send.mockReset().mockImplementation(async (request) => {
    if (request.operation === "model.call") {
      return { status: 200, body: null };
    }
    return model.reply.promise;
  });
  model.store.set(activeNotebookReplicaAtom, {
    ...model.replica,
    subscribeModelMessages(id, listener) {
      expect(id).toBe(model.id);
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  });
  const functions = {
    get_chat_history: vi.fn(),
    delete_chat_history: vi.fn(),
    delete_chat_message: vi.fn(),
    send_prompt: vi.fn(),
    cancel_prompt: vi.fn(),
  };
  onTestFinished(() => {
    for (const fn of Object.values(functions)) {
      expect(fn).not.toHaveBeenCalled();
    }
  });
  const view = () => {
    const host = document.createElement("div");
    const wrapper = document.createElement("div");
    wrapper.dataset.modelId = model.id;
    wrapper.append(host);
    return render(
      <Provider store={model.store}>
        <TooltipProvider>
          {ChatPlugin.render({
            host,
            value: { messages: [] },
            setValue: vi.fn(),
            functions,
            data: {
              config,
              prompts: [],
              showConfigurationControls: false,
              allowAttachments: false,
              disabled: false,
            },
          })}
        </TooltipProvider>
      </Provider>,
    );
  };
  function post(event: ChatEvent) {
    act(() => {
      for (const listener of listeners) {
        listener({ id: model.id, content: event });
      }
    });
  }
  return { model, view, post };
}

async function sentPrompt(model: ReturnType<typeof mockModel>) {
  await waitFor(() => expect(model.send).toHaveBeenCalledOnce());
  const [request] = model.send.mock.calls[0];
  expect(request).toMatchObject({
    operation: "model.call",
    params: { model_id: model.id, function: "send_prompt" },
  });
  const { request_id, messages } = Chat.rpcs.send_prompt.args.parse(
    request.body,
  );
  assert(request_id);
  model.send.mockClear();
  return { request_id, messages };
}

const prompt = {
  id: "user",
  role: "user",
  content: "hello",
  parts: [{ type: "text", text: "hello" }],
} as const;

it.each([false, true])(
  "retries a rejected first prompt (peer turn: %s)",
  async (peerTurn) => {
    const { model, view, post } = setup();
    model.send.mockRejectedValueOnce(new Error("Chat is busy"));
    view();
    const input = await screen.findByLabelText("Prompt");
    fireEvent.change(input, { target: { value: "retry me" } });
    fireEvent.click(screen.getByLabelText("Send message"));
    const rejected = await sentPrompt(model);
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(input).toHaveValue("retry me");
    const peer = peerTurn
      ? [
          { ...prompt, parts: [...prompt.parts] },
          {
            id: "reply",
            role: "assistant",
            content: "Hi",
            parts: [{ type: "text", text: "Hi" }],
          },
        ]
      : [];
    if (peerTurn) {
      act(() => model.publish({ value: { messages: peer } }));
      await screen.findByText("Hi");
    }
    fireEvent.click(retry);
    const { request_id, messages } = await sentPrompt(model);
    expect(request_id).not.toBe(rejected.request_id);
    expect(messages).toMatchObject([...peer, { content: "retry me" }]);
    post({
      type: "start",
      message_id: request_id,
      message: messages[peer.length],
    });
    expect(input).toHaveValue("");
    post({ type: "finish", message_id: request_id, status: "python" });
    await screen.findByLabelText("Send message");
    expect(model.send).not.toHaveBeenCalled();
  },
);

async function startTurn() {
  const { model, view, post } = setup();
  view();
  view();
  await waitFor(() =>
    expect(screen.getAllByLabelText("Prompt")).toHaveLength(2),
  );
  const [input] = screen.getAllByLabelText("Prompt");
  fireEvent.change(input, { target: { value: "hello" } });
  fireEvent.click(screen.getAllByLabelText("Send message")[0]);
  const { request_id: message_id, messages } = await sentPrompt(model);
  const message = { ...prompt, parts: [...prompt.parts], id: messages[0].id };
  post({ type: "start", message_id, message });
  post({
    type: "chunk",
    message_id,
    content: { type: "text-start", id: "t" },
  });
  post({
    type: "chunk",
    message_id,
    content: { type: "text-delta", id: "t", delta: "live" },
  });
  await waitFor(() => expect(screen.getAllByText("live")).toHaveLength(2));
  expect(screen.getAllByText("hello")).toHaveLength(2);
  expect(model.send).not.toHaveBeenCalled();
  return { model, view, post, message_id, message };
}

it.each(["python", "client"] as const)(
  "renders one turn in two views with %s finalization",
  async (status) => {
    const { model, view, post, message_id, message } = await startTurn();
    post({ type: "chunk", message_id, content: { type: "text-end", id: "t" } });
    if (status === "client") {
      post({
        type: "chunk",
        message_id,
        content: { type: "data-source", data: { page: 3 } },
      });
    }
    post({ type: "finish", message_id, status });
    const state = {
      value: {
        ...(status === "client" && { reply_to: message_id }),
        messages: [
          message,
          {
            id: message_id,
            role: "assistant",
            content: "saved",
            parts: [{ type: "text", text: "saved" }],
          },
        ],
      },
    };
    const reply = {
      id: message_id,
      role: "assistant",
      parts: [
        { type: "text", text: "live" },
        { type: "data-source", data: { page: 3 } },
      ],
    };
    const write = {
      operation: "model.write",
      body: {
        state: { value: { reply_to: message_id, messages: [message, reply] } },
      },
    };
    await waitFor(() =>
      expect(model.send.mock.calls.map(([request]) => request)).toMatchObject(
        status === "client" ? [write] : [],
      ),
    );
    if (status === "client") {
      act(() => {
        model.publish(state);
        model.reply.resolve(acceptedWrite(state));
      });
    } else {
      act(() => model.publish(state));
    }
    await waitFor(() => expect(screen.getAllByText("saved")).toHaveLength(2));
    expect(screen.queryByText("live")).toBeNull();
    view();
    await waitFor(() => expect(screen.getAllByText("saved")).toHaveLength(3));
    expect(model.send).toHaveBeenCalledTimes(status === "client" ? 1 : 0);
  },
);

it("continues a tool approval in one assistant entry across views", async () => {
  const { model, view, post } = setup();
  const assistant = {
    id: "assistant",
    role: "assistant",
    content: "",
    parts: [
      {
        type: "tool-weather",
        toolCallId: "call",
        state: "approval-requested",
        approval: { id: "approval" },
        input: {},
      },
    ],
  };
  const initial = {
    messages: [{ ...prompt, parts: [...prompt.parts] }, assistant],
  };
  model.publish({ value: initial });
  view();
  view();
  fireEvent.click((await screen.findAllByText("Approve"))[0]);
  const { request_id: message_id, messages } = await sentPrompt(model);
  expect(message_id).not.toBe(assistant.id);
  post({ type: "start", message_id, message: messages[1] });
  // The prior transcript already contains this assistant ID.
  act(() => model.publish({ value: { ...initial, reply_to: "earlier" } }));
  const chunks: ChatChunk["content"][] = [
    { type: "tool-output-available", toolCallId: "call", output: 42 },
    { type: "text-start", id: "t" },
    { type: "text-delta", id: "t", delta: "42 degrees" },
    { type: "text-end", id: "t" },
  ];
  for (const content of chunks) {
    post({ type: "chunk", message_id, content });
  }
  await waitFor(() =>
    expect(screen.getAllByText("42 degrees")).toHaveLength(2),
  );
  post({ type: "finish", message_id, status: "client" });
  await waitFor(() => expect(model.send).toHaveBeenCalledOnce());
  const [save] = model.send.mock.calls[0];
  assert(save.operation === "model.write");
  const state = Chat.state.parse(save.body.state);
  expect(state.value.reply_to).toBe(message_id);
  expect(state.value.messages).toMatchObject([
    messages[0],
    {
      id: assistant.id,
      parts: [
        { type: "tool-weather", state: "output-available", output: 42 },
        { type: "text", text: "42 degrees" },
      ],
    },
  ]);
  act(() => {
    model.publish(state);
    model.reply.resolve(acceptedWrite(state, true, 4));
  });
  await waitFor(() => {
    for (const button of screen.getAllByLabelText("Reset chat")) {
      expect(button).toBeEnabled();
    }
  });
  view();
  await waitFor(() =>
    expect(screen.getAllByText("42 degrees")).toHaveLength(3),
  );
});

it("waits for the matching cancellation before saving the partial reply once", async () => {
  const { post, message_id, message, model } = await startTurn();
  fireEvent.click(screen.getByLabelText("Stop generating"));
  expect(model.send.mock.calls[0][0]).toMatchObject({
    operation: "model.call",
    params: { model_id: model.id, function: "cancel_prompt" },
    body: { request_id: message_id },
  });
  await act(async () => {
    post({ type: "finish", message_id: "older", status: "cancelled" });
  });
  expect(model.send).toHaveBeenCalledOnce();
  expect(screen.getByLabelText("Stop generating")).toBeDisabled();
  post({ type: "chunk", message_id, content: { type: "text-end", id: "t" } });
  post({ type: "finish", message_id, status: "cancelled" });
  post({
    type: "chunk",
    message_id,
    content: { type: "text-delta", id: "t", delta: "stale" },
  });
  await waitFor(() =>
    expect(screen.getAllByLabelText("Send message")).toHaveLength(2),
  );
  expect(screen.queryByText(/stale/)).toBeNull();
  expect(model.send.mock.calls).toHaveLength(2);
  const [save] = model.send.mock.calls[1];
  assert(save.operation === "model.write");
  expect(save.params.model_id).toBe(model.id);
  const state = Chat.state.parse(save.body.state);
  expect(state.value.reply_to).toBeUndefined();
  expect(state.value.messages).toMatchObject([
    message,
    {
      role: "assistant",
      content: "live",
      parts: [{ type: "text", text: "live" }],
    },
  ]);
  act(() => {
    model.publish(state);
    model.reply.resolve(acceptedWrite(state));
  });
  await waitFor(() => expect(screen.getAllByText("live")).toHaveLength(2));
  expect(screen.queryByText(/stale/)).toBeNull();
});

it("discards a cancelled draft if the sender did not click Stop", async () => {
  const { post, message_id, model } = await startTurn();
  post({ type: "finish", message_id, status: "cancelled" });
  await waitFor(() =>
    expect(screen.getAllByLabelText("Send message")).toHaveLength(2),
  );
  expect(screen.queryByText("live")).toBeNull();
  expect(screen.queryByText("hello")).toBeNull();
  expect(model.send).not.toHaveBeenCalled();
});

it("discards a failed exchange before the next send and remount", async () => {
  const { post, model, view, message_id } = await startTurn();
  post({ type: "error", message_id, error: "Generation failed" });
  await screen.findByRole("button", { name: "Retry" });
  expect(screen.queryByText("live")).toBeNull();
  expect(screen.queryByText("hello")).toBeNull();

  fireEvent.change(screen.getAllByLabelText("Prompt")[0], {
    target: { value: "next" },
  });
  fireEvent.click(screen.getAllByLabelText("Send message")[0]);
  const next = await sentPrompt(model);
  expect(next.messages).toMatchObject([{ content: "next" }]);
  post({
    type: "start",
    message_id: next.request_id,
    message: next.messages[0],
  });
  post({ type: "finish", message_id: next.request_id, status: "python" });
  const reply = {
    id: next.request_id,
    role: "assistant",
    content: "saved",
    parts: [{ type: "text", text: "saved" }],
  };
  act(() => model.publish({ value: { messages: [...next.messages, reply] } }));
  view();
  await waitFor(() => expect(screen.getAllByText("saved")).toHaveLength(3));
  expect(screen.queryByText("live")).toBeNull();
  expect(screen.queryByText("hello")).toBeNull();
  expect(model.send).not.toHaveBeenCalled();
});

it("rejects malformed chunks in both views before saving a reply", async () => {
  const { post, model, message_id } = await startTurn();
  post({
    type: "chunk",
    message_id,
    content: { type: "text-delta", id: "t", delta: 42 },
  });
  post({ type: "finish", message_id, status: "client" });
  await screen.findByRole("button", { name: "Retry" });
  await waitFor(() => expect(screen.queryByText(/live/)).toBeNull());
  expect(model.send).not.toHaveBeenCalled();
});

it("can send from the saved transcript if the sender leaves before writing", async () => {
  const { post, view, model } = setup();
  view();
  const input = await screen.findByLabelText("Prompt");
  const message = { ...prompt, parts: [...prompt.parts] };
  post({ type: "start", message_id: "orphan", message });
  expect(screen.getByText("hello")).toBeDefined();
  post({ type: "finish", message_id: "orphan", status: "client" });
  fireEvent.change(input, { target: { value: "new prompt" } });
  fireEvent.click(screen.getByLabelText("Send message"));
  const { request_id: message_id, messages } = await sentPrompt(model);
  expect(messages).toMatchObject([{ content: "new prompt" }]);
  post({
    type: "start",
    message_id,
    message: { ...message, id: messages[0].id },
  });
  expect(screen.queryByText("hello")).toBeNull();
  post({ type: "finish", message_id, status: "python" });
  await screen.findByLabelText("Send message");
  expect(model.send).not.toHaveBeenCalled();
});

it("ignores partial streams on a late join and drops failed drafts", async () => {
  const { post, view, model } = setup();
  view();
  await screen.findByLabelText("Prompt");
  post({
    type: "chunk",
    message_id: "missed",
    content: { type: "text-start", id: "t" },
  });
  post({
    type: "chunk",
    message_id: "missed",
    content: { type: "text-delta", id: "t", delta: "tail" },
  });
  post({ type: "finish", message_id: "missed", status: "client" });
  const message = { ...prompt, parts: [...prompt.parts] };
  post({ type: "start", message_id: "other", message });
  expect(screen.getByText("hello")).toBeDefined();
  post({ type: "error", message_id: "other", error: "Generation failed" });
  expect(screen.queryByText("hello")).toBeNull();
  expect(screen.queryByText("tail")).toBeNull();
  expect(model.send).not.toHaveBeenCalled();
});
