/* Copyright 2026 Marimo. All rights reserved. */
import { readUIMessageStream, type UIMessage, type UIMessageChunk } from "ai";
import { useEffect, useRef, useState } from "react";
import { Logger } from "@/utils/Logger";

/** Render other clients' prompts without invoking the local chat transport. */
export function useObservedMessages(host: HTMLElement, enabled: boolean) {
  const streams = useRef(
    new Map<string, ReadableStreamDefaultController<UIMessageChunk>>(),
  );
  const [messages, setMessages] = useState<ReadonlyMap<string, UIMessage>>(
    new Map(),
  );
  useEffect(() => {
    const active = streams.current;
    return () => {
      for (const controller of active.values()) {
        controller.close();
      }
      active.clear();
      setMessages(new Map());
    };
  }, [host, enabled]);

  function receive(id: string, chunk: UIMessageChunk | null, final: boolean) {
    if (!enabled) {
      return;
    }
    const active = streams.current;
    if (!active.has(id) && chunk) {
      const stream = new ReadableStream<UIMessageChunk>({
        start(controller) {
          active.set(id, controller);
        },
      });
      const controller = active.get(id);
      const consume = async () => {
        for await (const message of readUIMessageStream<UIMessage>({
          stream,
          message: { id, role: "assistant", parts: [] },
        })) {
          if (active.get(id) === controller) {
            setMessages((old) => new Map(old).set(id, message));
          }
        }
      };
      void consume().catch((error: unknown) =>
        Logger.warn("Chat preview failed", error),
      );
    }
    const controller = active.get(id);
    if (chunk) {
      controller?.enqueue(chunk);
    }
    if (final && controller) {
      controller.close();
      active.delete(id);
      setMessages((old) => {
        const next = new Map(old);
        next.delete(id);
        return next;
      });
    }
  }
  return { messages, receive };
}
