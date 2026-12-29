/* Copyright 2026 Marimo. All rights reserved. */

import type { ModelPost } from "@marimo-team/client/protocol";
import { Chat, type ChatEvent } from "@marimo-team/client/widgets/chat";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { UIMessage } from "ai";
import { Provider } from "jotai";
import { assert, expect, it, onTestFinished, vi } from "vitest";
import { acceptedWrite, mockModel } from "@/__mocks__/model";
import { TooltipProvider } from "@/components/ui/tooltip";
import { activeNotebookReplicaAtom } from "@/core/session/active-notebook";
import { ChatPlugin } from "../ChatPlugin";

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
  renderUIMessage: ({ message }: { message: UIMessage }) =>
    message.parts.map((part) => ("text" in part ? part.text : "")).join(""),
}));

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
        messages: [
          message,
          {
            id: "assistant",
            role: "assistant",
            content: "saved",
            parts: [{ type: "text", text: "saved" }],
          },
        ],
      },
    };
    const reply = {
      role: "assistant",
      parts: [
        { type: "text", text: "live" },
        { type: "data-source", data: { page: 3 } },
      ],
    };
    const write = {
      operation: "model.write",
      body: { state: { value: { messages: [message, reply] } } },
    };
    await waitFor(() =>
      expect(model.send.mock.calls.map(([request]) => request)).toMatchObject(
        status === "client" ? [write] : [],
      ),
    );
    if (status === "client") {
      act(() => {
        model.publishWrite(state);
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

it("cancels the original request and ignores late chunks", async () => {
  const { post, message_id, message, model } = await startTurn();
  fireEvent.click(screen.getByLabelText("Stop generating"));
  expect(model.send.mock.calls[0][0]).toMatchObject({
    operation: "model.call",
    params: { model_id: model.id, function: "cancel_prompt" },
    body: { request_id: message_id },
  });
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
  expect(state.value.messages).toMatchObject([
    message,
    {
      role: "assistant",
      content: "live",
      parts: [{ type: "text", text: "live" }],
    },
  ]);
  act(() => {
    model.publishWrite(state);
    model.reply.resolve(acceptedWrite(state));
  });
  await waitFor(() => expect(screen.getAllByText("live")).toHaveLength(2));
  expect(screen.queryByText(/stale/)).toBeNull();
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
