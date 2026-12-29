/* Copyright 2026 Marimo. All rights reserved. */

import {
  Chat,
  type ChatEvent,
  type ChatStart,
} from "@marimo-team/client/widgets/chat";
import { readUIMessageStream, type UIMessage, type UIMessageChunk } from "ai";
import { useAtomValue } from "jotai";
import { useLayoutEffect, useRef, useState } from "react";
import useEvent from "react-use-event-hook";
import { activeNotebookReplicaAtom } from "@/core/session/active-notebook";
import { Logger } from "@/utils/Logger";
import { isUIMessage } from "./types";

interface Observation {
  input: UIMessage;
  reply?: UIMessage;
  controller?: ReadableStreamDefaultController<UIMessageChunk>;
}

/** Passive views parse the same SDK chunks without running useChat's tools or onFinish. */
export function useChatMessages(
  modelId: string | undefined,
  confirmed: UIMessage[],
  local: UIMessage[],
  onLocal: (event: ChatEvent) => boolean,
) {
  const replica = useAtomValue(activeNotebookReplicaAtom);
  const streams = useRef(new Map<string, Observation>());
  const [drafts, setDrafts] = useState<Observation[]>([]);
  const [error, setError] = useState<Error>();

  function publish() {
    setDrafts([...streams.current.values()].map((draft) => ({ ...draft })));
  }

  async function observe(event: ChatStart) {
    const input = event.message;
    if (!isUIMessage(input)) {
      return;
    }
    const draft: Observation = { input };
    const stream = new ReadableStream<UIMessageChunk>({
      start(controller) {
        draft.controller = controller;
      },
    });
    streams.current.set(event.message_id, draft);
    publish();
    const message: UIMessage =
      input.role === "assistant"
        ? input
        : { id: event.message_id, role: "assistant", parts: [] };
    try {
      for await (const reply of readUIMessageStream({
        message,
        stream,
        terminateOnError: true,
      })) {
        if (streams.current.get(event.message_id) !== draft) {
          return;
        }
        draft.reply = reply;
        publish();
      }
    } catch (cause) {
      if (streams.current.get(event.message_id) === draft) {
        streams.current.delete(event.message_id);
        setError(cause instanceof Error ? cause : new Error(String(cause)));
        publish();
      }
    }
  }

  const receive = useEvent((content: unknown) => {
    const parsed = Chat.messages.safeParse(content);
    if (!parsed.success) {
      Logger.warn("Invalid chat event", parsed.error);
      return;
    }
    const event = parsed.data;
    if (event.type === "start") {
      setError(undefined);
      // The sender can disconnect before it submits a structured reply.
      // A new turn always starts from the saved transcript.
      for (const [id, draft] of streams.current) {
        if (!draft.controller) {
          streams.current.delete(id);
          publish();
        }
      }
    }
    if (onLocal(event)) {
      return;
    }
    const draft = streams.current.get(event.message_id);
    if (event.type === "start") {
      if (!draft) {
        void observe(event);
      }
      return;
    }
    if (!draft?.controller) {
      return;
    }
    if (event.type === "chunk") {
      draft.controller.enqueue(event.content as UIMessageChunk);
      return;
    }
    draft.controller.close();
    draft.controller = undefined;
    if (event.type === "error" || event.status === "cancelled") {
      streams.current.delete(event.message_id);
      if (event.type === "error") {
        setError(new Error(event.error));
      }
    }
    publish();
  });

  useLayoutEffect(() => {
    if (!modelId || !replica) {
      return;
    }
    const unsubscribe = replica.subscribeModelMessages(modelId, ({ content }) =>
      receive(content),
    );
    const active = streams.current;
    return () => {
      unsubscribe();
      for (const draft of active.values()) {
        draft.controller?.close();
      }
      active.clear();
    };
  }, [modelId, replica, receive]);

  useLayoutEffect(() => {
    for (const [id, draft] of streams.current) {
      if (confirmed.some((message) => message.id === draft.input.id)) {
        draft.controller?.close();
        streams.current.delete(id);
        publish();
      }
    }
  }, [confirmed]);

  if (drafts.length === 0) {
    return { messages: local, observing: false, streaming: false, error };
  }
  const messages = [...local];
  for (const { input, reply } of drafts) {
    const index = messages.findIndex((message) => message.id === input.id);
    if (index !== -1) {
      messages.splice(index);
    }
    if (reply && input.role === "assistant") {
      messages.push(reply);
    } else {
      messages.push(input);
      if (reply) {
        messages.push(reply);
      }
    }
  }
  return {
    messages,
    observing: true,
    streaming: drafts.some((draft) => draft.controller !== undefined),
    error,
  };
}
