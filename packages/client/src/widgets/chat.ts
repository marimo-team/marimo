/* Copyright 2026 Marimo. All rights reserved. */
// Generated from marimo/_plugins/ui/_contracts. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen:widgets

import * as zod from "zod";

const CancelPromptRequestShape = {
  /** The request_id sent with the prompt. */
  request_id: zod.string().describe("The request_id sent with the prompt."),
};

/** Stop one pending turn without affecting other turns. */
export const CancelPromptRequest: zod.ZodObject<
  typeof CancelPromptRequestShape
> = zod
  .strictObject(CancelPromptRequestShape)
  .describe("Stop one pending turn without affecting other turns.");

export type CancelPromptRequest = zod.input<typeof CancelPromptRequest>;
/** Stop one pending turn without affecting other turns. */
export type CancelPromptRequestOutput = zod.output<typeof CancelPromptRequest>;

export const ChatJsonValue = zod.json();

export type ChatJsonValue = zod.input<typeof ChatJsonValue>;
export type ChatJsonValueOutput = zod.output<typeof ChatJsonValue>;

const ChatChunkShape = {
  /** The request_id of the prompt. Use this ID to group events within a model. */
  message_id: zod
    .string()
    .describe(
      "The request_id of the prompt. Use this ID to group events within a model.",
    ),
  /** Incremental reply data. */
  type: zod
    .literal("chunk")
    .meta({ title: "Type", description: "Incremental reply data." }),
  /** One AI SDK UIMessageChunk, including block IDs and deltas. */
  content: zod
    .record(zod.string(), ChatJsonValue)
    .describe("One AI SDK UIMessageChunk, including block IDs and deltas."),
};

/** Feed this chunk to the AI SDK UI message stream in arrival order. */
export const ChatChunk: zod.ZodObject<typeof ChatChunkShape> = zod
  .object(ChatChunkShape)
  .describe(
    "Feed this chunk to the AI SDK UI message stream in arrival order.",
  );

export type ChatChunk = zod.input<typeof ChatChunk>;
/** Feed this chunk to the AI SDK UI message stream in arrival order. */
export type ChatChunkOutput = zod.output<typeof ChatChunk>;

const ChatSettingsShape = {
  /** Maximum number of tokens in the reply. */
  max_tokens: zod
    .union([zod.int(), zod.null()])
    .describe("Maximum number of tokens in the reply."),
  /** Sampling temperature. Higher values increase randomness. */
  temperature: zod
    .union([zod.number(), zod.null()])
    .describe("Sampling temperature. Higher values increase randomness."),
  /** Cumulative probability cutoff for token sampling. */
  top_p: zod
    .union([zod.number(), zod.null()])
    .describe("Cumulative probability cutoff for token sampling."),
  /** Number of candidate tokens to consider at each step. */
  top_k: zod
    .union([zod.int(), zod.null()])
    .describe("Number of candidate tokens to consider at each step."),
  /** Penalty based on how often a token appeared. */
  frequency_penalty: zod
    .union([zod.number(), zod.null()])
    .describe("Penalty based on how often a token appeared."),
  /** Penalty for a token that already appeared. */
  presence_penalty: zod
    .union([zod.number(), zod.null()])
    .describe("Penalty for a token that already appeared."),
};

/** Generation settings passed to the callable. Null leaves a setting unspecified. */
export const ChatSettings: zod.ZodObject<typeof ChatSettingsShape> = zod
  .strictObject(ChatSettingsShape)
  .describe(
    "Generation settings passed to the callable. Null leaves a setting unspecified.",
  );

export type ChatSettings = zod.input<typeof ChatSettings>;
/** Generation settings passed to the callable. Null leaves a setting unspecified. */
export type ChatSettingsOutput = zod.output<typeof ChatSettings>;

export const chatConfigDisabledDefault = false;

const ChatConfigShape = {
  /** Markdown label, or null for no label. */
  label: zod
    .union([zod.string(), zod.null()])
    .describe("Markdown label, or null for no label."),
  /** Suggested prompts. Omit for none. */
  prompts: zod
    .array(zod.string())
    .optional()
    .describe("Suggested prompts. Omit for none."),
  /** Let the user adjust generation settings in this view. */
  "show-configuration-controls": zod
    .boolean()
    .describe("Let the user adjust generation settings in this view."),
  /** Initial settings for new prompts. */
  config: ChatSettings.describe("Initial settings for new prompts."),
  /** Allow all files, no files, or a list of accepted file types. */
  "allow-attachments": zod
    .union([zod.boolean(), zod.array(zod.string())])
    .describe("Allow all files, no files, or a list of accepted file types."),
  /** Maximum height in pixels. Omit for no limit. */
  "max-height": zod
    .int()
    .optional()
    .describe("Maximum height in pixels. Omit for no limit."),
  /** Disable new prompts. Defaults to false. */
  disabled: zod
    .boolean()
    .default(chatConfigDisabledDefault)
    .describe("Disable new prompts. Defaults to false."),
};

/** Input options and initial settings for a chat view. */
export const ChatConfig: zod.ZodObject<typeof ChatConfigShape> = zod
  .object(ChatConfigShape)
  .describe("Input options and initial settings for a chat view.");

export type ChatConfig = zod.input<typeof ChatConfig>;
/** Input options and initial settings for a chat view. */
export type ChatConfigOutput = zod.output<typeof ChatConfig>;

const ChatErrorShape = {
  /** The request_id of the prompt. Use this ID to group events within a model. */
  message_id: zod
    .string()
    .describe(
      "The request_id of the prompt. Use this ID to group events within a model.",
    ),
  /** Generation failed. */
  type: zod
    .literal("error")
    .meta({ title: "Type", description: "Generation failed." }),
  /** Failure reported by the Python callable. */
  error: zod.string().describe("Failure reported by the Python callable."),
};

/** Stop the stream and discard the failed draft. */
export const ChatError: zod.ZodObject<typeof ChatErrorShape> = zod
  .object(ChatErrorShape)
  .describe("Stop the stream and discard the failed draft.");

export type ChatError = zod.input<typeof ChatError>;
/** Stop the stream and discard the failed draft. */
export type ChatErrorOutput = zod.output<typeof ChatError>;

const ChatFinishShape = {
  /** The request_id of the prompt. Use this ID to group events within a model. */
  message_id: zod
    .string()
    .describe(
      "The request_id of the prompt. Use this ID to group events within a model.",
    ),
  /** End of a turn. */
  type: zod
    .literal("finish")
    .meta({ title: "Type", description: "End of a turn." }),
  /** Python saves plain replies. The initiating client saves structured replies. Cancellation alone saves nothing. On Stop, the editor's initiating view saves the partial reply. */
  status: zod
    .enum(["python", "client", "cancelled"])
    .describe(
      "Python saves plain replies. The initiating client saves structured replies. Cancellation alone saves nothing. On Stop, the editor's initiating view saves the partial reply.",
    ),
};

/** Close the draft stream. Only the sender may submit a structured reply. */
export const ChatFinish: zod.ZodObject<typeof ChatFinishShape> = zod
  .object(ChatFinishShape)
  .describe(
    "Close the draft stream. Only the sender may submit a structured reply.",
  );

export type ChatFinish = zod.input<typeof ChatFinish>;
/** Close the draft stream. Only the sender may submit a structured reply. */
export type ChatFinishOutput = zod.output<typeof ChatFinish>;

const ChatWireMessageShape = {
  /** Stable ID of this transcript entry. */
  id: zod.string().describe("Stable ID of this transcript entry."),
  /** Author of the message. */
  role: zod
    .enum(["user", "assistant", "system"])
    .describe("Author of the message."),
  /** Text or rendered content for Python. Null for parts without text. */
  content: zod
    .union([zod.string(), zod.null()])
    .describe(
      "Text or rendered content for Python. Null for parts without text.",
    ),
  /** AI SDK UI message parts in display order, including files and tool results. */
  parts: zod
    .array(zod.record(zod.string(), ChatJsonValue))
    .describe(
      "AI SDK UI message parts in display order, including files and tool results.",
    ),
  /** Optional application metadata for this message. */
  metadata: ChatJsonValue.optional().describe(
    "Optional application metadata for this message.",
  ),
};

/** One AI SDK UI message. Parts preserve structured content across reconnects. */
export const ChatWireMessage: zod.ZodObject<typeof ChatWireMessageShape> = zod
  .strictObject(ChatWireMessageShape)
  .describe(
    "One AI SDK UI message. Parts preserve structured content across reconnects.",
  );

export type ChatWireMessage = zod.input<typeof ChatWireMessage>;
/** One AI SDK UI message. Parts preserve structured content across reconnects. */
export type ChatWireMessageOutput = zod.output<typeof ChatWireMessage>;

const ChatStartShape = {
  /** The request_id of the prompt. Use this ID to group events within a model. */
  message_id: zod
    .string()
    .describe(
      "The request_id of the prompt. Use this ID to group events within a model.",
    ),
  /** Start of a turn. */
  type: zod
    .literal("start")
    .meta({ title: "Type", description: "Start of a turn." }),
  /** Last input message. Replace an existing entry with the same ID for tool continuations. */
  message: ChatWireMessage.describe(
    "Last input message. Replace an existing entry with the same ID for tool continuations.",
  ),
};

/** Open a local draft for this turn. Ignore events for turns whose start was missed. */
export const ChatStart: zod.ZodObject<typeof ChatStartShape> = zod
  .object(ChatStartShape)
  .describe(
    "Open a local draft for this turn. Ignore events for turns whose start was missed.",
  );

export type ChatStart = zod.input<typeof ChatStart>;
/** Open a local draft for this turn. Ignore events for turns whose start was missed. */
export type ChatStartOutput = zod.output<typeof ChatStart>;

const ChatValueShape = {
  /** For a client-completed structured turn, the request_id of its finish event. Omit on history edits. */
  reply_to: zod
    .string()
    .optional()
    .describe(
      "For a client-completed structured turn, the request_id of its finish event. Omit on history edits.",
    ),
  /** Messages in chronological order. An empty list clears the conversation. */
  messages: zod
    .array(ChatWireMessage)
    .describe(
      "Messages in chronological order. An empty list clears the conversation.",
    ),
};

/** The saved conversation. */
export const ChatValue: zod.ZodObject<typeof ChatValueShape> = zod
  .object(ChatValueShape)
  .describe("The saved conversation.");

export type ChatValue = zod.input<typeof ChatValue>;
/** The saved conversation. */
export type ChatValueOutput = zod.output<typeof ChatValue>;

const ChatStateShape = {
  /** Replace the transcript after a structured reply or a history edit. */
  value: ChatValue.describe(
    "Replace the transcript after a structured reply or a history edit.",
  ),
};

/** Shared state excludes in-progress replies. */
export const ChatState: zod.ZodObject<typeof ChatStateShape> = zod
  .object(ChatStateShape)
  .describe("Shared state excludes in-progress replies.");

export type ChatState = zod.input<typeof ChatState>;
/** Shared state excludes in-progress replies. */
export type ChatStateOutput = zod.output<typeof ChatState>;

export const sendMessageRequestRequestIdDefault = null;

const SendMessageRequestShape = {
  /** Messages in chronological order, including the new input. */
  messages: zod
    .array(ChatWireMessage)
    .describe("Messages in chronological order, including the new input."),
  /** Settings for this turn. */
  config: ChatSettings.describe("Settings for this turn."),
  /** Unique ID for matching live events and cancelling this turn. Omit to generate one in Python. */
  request_id: zod
    .union([zod.string(), zod.null()])
    .default(sendMessageRequestRequestIdDefault)
    .describe(
      "Unique ID for matching live events and cancelling this turn. Omit to generate one in Python.",
    ),
};

/** Start one turn with the complete conversation, including the new prompt. */
export const SendMessageRequest: zod.ZodObject<typeof SendMessageRequestShape> =
  zod
    .strictObject(SendMessageRequestShape)
    .describe(
      "Start one turn with the complete conversation, including the new prompt.",
    );

export type SendMessageRequest = zod.input<typeof SendMessageRequest>;
/** Start one turn with the complete conversation, including the new prompt. */
export type SendMessageRequestOutput = zod.output<typeof SendMessageRequest>;

export const ChatEvent = zod.union([
  ChatStart,
  ChatChunk,
  ChatFinish,
  ChatError,
]);

export type ChatEvent = zod.input<typeof ChatEvent>;
export type ChatEventOutput = zod.output<typeof ChatEvent>;

/**
 * Exchange messages with a Python callable.
 *
 * Group live events by message_id from start through finish or error. Display the draft until Python confirms the transcript. On reconnect, read value.messages without replaying chunks.
 */
export const Chat = {
  id: "marimo.ui.chat.v1",
  config: ChatConfig,
  state: ChatState,
  messages: ChatEvent,
  rpcs: {
    /**
     * Start a reply and return once generation is scheduled.
     *
     * One turn at a time until saved. Match message_id to request_id until finish or error. Save client responses with reply_to within 30 seconds.
     */
    send_prompt: { args: SendMessageRequest, result: zod.null() },
    /**
     * Cancel a pending reply by request ID.
     *
     * A missing or completed turn has no effect.
     */
    cancel_prompt: { args: CancelPromptRequest, result: zod.null() },
  },
} as const;
