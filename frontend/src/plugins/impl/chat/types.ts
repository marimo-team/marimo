/* Copyright 2026 Marimo. All rights reserved. */

import {
  ChatValue,
  type ChatWireMessage,
} from "@marimo-team/client/widgets/chat";
import type { UIMessage } from "ai";

export type ChatRole = "system" | "user" | "assistant";

export interface ChatMessage extends UIMessage {
  content: string | null; // Content is only added for backwards compatibility
}

export function withContent(message: UIMessage): ChatMessage {
  return {
    ...message,
    content: message.parts
      .map((part) => ("text" in part ? part.text : ""))
      .join("\n"),
  };
}

export function isUIMessage(
  message: ChatWireMessage,
): message is ChatWireMessage & UIMessage {
  return message.parts.every((part) => typeof part.type === "string");
}

export function toChatValue(messages: UIMessage[]): ChatValue {
  // The SDK includes undefined optional fields. Drop them before wire validation.
  return ChatValue.parse(
    JSON.parse(JSON.stringify({ messages: messages.map(withContent) })),
  );
}

/**
 * These are snake_case because they come from the backend,
 * and are not modified when sent to the frontend.
 */
export interface ChatConfig {
  max_tokens: number | null;
  temperature: number | null;
  top_p: number | null;
  top_k: number | null;
  frequency_penalty: number | null;
  presence_penalty: number | null;
}

export interface SendMessageRequest<Message extends UIMessage = ChatMessage> {
  request_id: string;
  messages: Message[];
  config: ChatConfig;
}

export interface CancelPromptRequest {
  request_id: string;
}
