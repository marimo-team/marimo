/* Copyright 2026 Marimo. All rights reserved. */

import { type UIMessage, useChat } from "@ai-sdk/react";
import type { ChatFinish } from "@marimo-team/client/widgets/chat";
import { ChatBubbleIcon } from "@radix-ui/react-icons";
import { Popover as PopoverPrimitive } from "radix-ui";

const PopoverAnchor = PopoverPrimitive.Anchor;

import type { ReactCodeMirrorRef } from "@uiw/react-codemirror";
import type { TextUIPart } from "ai";
import {
  BotMessageSquareIcon,
  HelpCircleIcon,
  PaperclipIcon,
  RotateCwIcon,
  SendHorizontalIcon,
  SettingsIcon,
  SquareIcon,
  Trash2Icon,
  X,
} from "lucide-react";
import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { z } from "zod";
import {
  describeChatAbortReason,
  getAbortReasonFromChunk,
  resolveChatAbortReason,
} from "@/components/chat/chat-abort";
import { renderUIMessage } from "@/components/chat/chat-display";
import {
  convertToFileUIPart,
  hasPendingToolCalls,
} from "@/components/chat/chat-utils";
import {
  type AdditionalCompletions,
  PromptInput,
} from "@/components/editor/ai/prompt-input";
import { CopyClipboardIcon } from "@/components/icons/copy-icon";
import { Spinner } from "@/components/icons/spinner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NumberField } from "@/components/ui/number-field";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Tooltip } from "@/components/ui/tooltip";
import { moveToEndOfEditor } from "@/core/codemirror/utils";
import { MarimoIncomingMessageEvent } from "@/core/dom/events";
import { useAsyncData } from "@/hooks/useAsyncData";
import {
  type HTMLElementNotDerivedFromRef,
  useEventListener,
} from "@/hooks/useEventListener";
import { cn } from "@/utils/cn";
import { Logger } from "@/utils/Logger";
import { Objects } from "@/utils/objects";
import { Strings } from "@/utils/strings";
import { generateUUID } from "@/utils/uuid";
import { ErrorBanner } from "../common/error-banner";
import type { PluginFunctions } from "./ChatPlugin";
import {
  assistantMessage,
  createChatStream,
  useChatMessages,
} from "./messages";
import type { ChatConfig, SendMessageRequest } from "./types";

interface ChatProps {
  prompts: string[];
  config: ChatConfig;
  showConfigurationControls: boolean;
  maxHeight?: number;
  allowAttachments: boolean | string[];
  disabled: boolean;
  value: UIMessage[];
  replyTo?: string;
  setValue: (messages: UIMessage[], replyTo?: string) => void;
  send_prompt: (request: SendMessageRequest<UIMessage>) => Promise<unknown>;
  cancel_prompt: PluginFunctions["cancel_prompt"];
  host: HTMLElement;
}

type Props = ChatProps &
  (
    | (Omit<PluginFunctions, "send_prompt" | "cancel_prompt"> & {
        modelId?: undefined;
      })
    | { modelId: string }
  );

const ChatMessageIncomingSchema = z.object({
  type: z.literal("stream_chunk"),
  message_id: z.string(),
  content: z.unknown(),
  is_final: z.boolean().optional(),
});

type ChatMessageIncoming = z.infer<typeof ChatMessageIncomingSchema>;

export interface IncomingChatChunkRefs {
  controllerRef: {
    current: ReadableStreamDefaultController<unknown> | null;
  };
  activeRequestIdRef: { current: string | null };
}

/**
 * Route a single incoming chunk to the active stream controller, dropping it
 * if it belongs to a stale (aborted-but-not-yet-cancelled) backend run.
 */
export function routeIncomingChatChunk(
  message: ChatMessageIncoming,
  refs: IncomingChatChunkRefs,
): "enqueued" | "closed" | "dropped-no-controller" | "dropped-stale" {
  const { controllerRef, activeRequestIdRef } = refs;
  const controller = controllerRef.current;
  if (controller === null) {
    return "dropped-no-controller";
  }
  const activeRequestId = activeRequestIdRef.current;
  if (activeRequestId !== null && message.message_id !== activeRequestId) {
    Logger.debug("Dropping stale chat chunk", {
      chunkRequestId: message.message_id,
      activeRequestId,
    });
    return "dropped-stale";
  }
  if (message.content != null) {
    controller.enqueue(message.content);
  }
  if (message.is_final) {
    controller.close();
    controllerRef.current = null;
    activeRequestIdRef.current = null;
    return "closed";
  }
  return "enqueued";
}

export const Chatbot: React.FC<Props> = (props) => {
  const [input, setInput] = useState("");
  const [config, setConfig] = useState<ChatConfig>(props.config);
  const [prevPropsConfig, setPrevPropsConfig] = useState<ChatConfig>(
    props.config,
  );
  const [files, setFiles] = useState<File[] | undefined>(undefined);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const codeMirrorInputRef = useRef<ReactCodeMirrorRef>(null);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  const configChanged = Object.keys(props.config).some(
    (key) =>
      props.config[key as keyof ChatConfig] !==
      prevPropsConfig[key as keyof ChatConfig],
  );

  if (configChanged) {
    setConfig(props.config);
    setPrevPropsConfig(props.config);
  }

  const frontendStreamControllerRef =
    useRef<ReadableStreamDefaultController<unknown> | null>(null);

  // The request_id of the currently-active prompt run. Chunks arriving with a
  // different message_id are stale (from an aborted-but-not-yet-cancelled run
  // on the kernel) and must be dropped
  const activeRequestIdRef = useRef<string | null>(null);
  const resetFiles = () => {
    setFiles(undefined);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };
  const resetInput = () => {
    const codemirrorView = codeMirrorInputRef.current?.view;
    // Clear input immediately by directly manipulating the editor
    // There is some delay if we use setInput("") only
    if (codemirrorView) {
      const docLength = codemirrorView.state.doc.length;
      codemirrorView.dispatch({
        changes: { from: 0, to: docLength, insert: "" },
      });
    }
    setInput("");
  };

  const finish = useRef<ChatFinish | null>(null);
  const [isStopping, setIsStopping] = useState(false);
  const [submittedPrompt, setSubmittedPrompt] = useState<UIMessage["parts"]>();
  const lastAbortReasonRef = useRef<string | null>(null);
  const [abortNotice, setAbortNotice] = useState<string | null>(null);
  const clearAbortState = () => {
    lastAbortReasonRef.current = null;
    setAbortNotice(null);
  };

  const { data: backendMessages } = useAsyncData(async () => {
    if (props.modelId !== undefined) {
      return [];
    }
    const response = await props.get_chat_history({});
    return response.messages;
  }, []);

  // Use props.value (persisted plugin state) if available,
  // otherwise fall back to backend messages.
  // This ensures messages persist when switching between edit/app views.
  const initialMessages =
    props.modelId || props.value.length > 0 ? props.value : backendMessages;

  const {
    messages: localMessages,
    sendMessage,
    setMessages,
    status,
    stop,
    error,
    regenerate,
    clearError,
    addToolApprovalResponse,
  } = useChat({
    sendAutomaticallyWhen: ({ messages }) =>
      !isStopping && hasPendingToolCalls(messages),
    transport: {
      reconnectToStream: async () => null,
      sendMessages: async ({ messages, abortSignal }) => {
        const requestId = generateUUID();
        clearAbortState();
        finish.current = null;

        const clearStream = () => {
          if (activeRequestIdRef.current === requestId) {
            frontendStreamControllerRef.current = null;
            activeRequestIdRef.current = null;
          }
        };
        const stream = createChatStream(
          {
            start(controller) {
              frontendStreamControllerRef.current = controller;
              activeRequestIdRef.current = requestId;
            },
            cancel: clearStream,
          },
          (chunk) => {
            const reason = getAbortReasonFromChunk(chunk);
            if (reason !== undefined) {
              lastAbortReasonRef.current = reason;
            }
          },
        );
        abortSignal?.addEventListener(
          "abort",
          () => {
            if (activeRequestIdRef.current !== requestId) {
              return;
            }
            clearStream();
            void props
              .cancel_prompt({ request_id: requestId })
              .catch((error) => {
                Logger.debug("cancel_prompt failed", { error });
              });
          },
          { once: true },
        );

        void props
          .send_prompt({ request_id: requestId, messages, config })
          .catch((error: unknown) => {
            if (activeRequestIdRef.current === requestId) {
              frontendStreamControllerRef.current?.error(error);
              clearStream();
            }
          });
        return stream;
      },
    },
    messages: initialMessages,
    onFinish: ({ messages, isAbort, finishReason, isError }) => {
      const result = finish.current;
      const stopped = isStopping && result?.status === "cancelled";
      setIsStopping(false);
      if (props.modelId && isError) {
        setMessages(props.value);
        return;
      }
      setSubmittedPrompt(undefined);
      if (!props.modelId) {
        resetFiles();
      }
      Logger.debug("Finished streaming message:", { finishReason, isAbort });

      if (isAbort || stopped) {
        const reason = resolveChatAbortReason({
          isAbort: true,
          streamReason: lastAbortReasonRef.current,
        });
        clearAbortState();
        if (reason != null) {
          const description = describeChatAbortReason(reason);
          Logger.debug("Chat stream aborted", { reason, finishReason });
          setAbortNotice(description);
        }
      } else {
        clearAbortState();
      }

      if (!props.modelId || stopped) {
        props.setValue(messages);
      } else if (result?.status === "client") {
        props.setValue(messages, result.message_id);
      } else if (result?.status === "cancelled") {
        setMessages(props.value);
      }
    },
    onError: (error) => {
      Logger.error("An error occurred:", error);
    },
  });

  const isLoading = status === "submitted" || status === "streaming";

  function stopGenerating() {
    if (!props.modelId) {
      return stop();
    }
    // Python rejects history edits until it posts the matching finish event.
    const requestId = activeRequestIdRef.current;
    if (requestId && !isStopping) {
      setIsStopping(true);
      void props.cancel_prompt({ request_id: requestId }).catch((error) => {
        if (requestId === activeRequestIdRef.current) {
          setIsStopping(false);
          Logger.warn("cancel_prompt failed", { error });
        }
      });
    }
  }

  const applied = useRef(props.value);
  useLayoutEffect(() => {
    if (props.modelId && !isLoading && applied.current !== props.value) {
      applied.current = props.value;
      setMessages(props.value);
    }
  }, [props.modelId, props.value, isLoading, setMessages]);

  function receiveChunk(chunk: ChatMessageIncoming) {
    routeIncomingChatChunk(chunk, {
      controllerRef: frontendStreamControllerRef,
      activeRequestIdRef,
    });
  }

  const {
    messages,
    observing,
    streaming: observerStreaming,
    error: observerError,
  } = useChatMessages(props, localMessages, (event) => {
    if (event.message_id !== activeRequestIdRef.current) {
      return false;
    }
    if (event.type === "start") {
      frontendStreamControllerRef.current?.enqueue({
        type: "start",
        messageId: assistantMessage(event).id,
      });
      const text = submittedPrompt?.[0];
      if (text?.type === "text" && text.text === input) {
        resetInput();
        resetFiles();
      }
    } else if (event.type === "error") {
      frontendStreamControllerRef.current?.error(new Error(event.error));
      frontendStreamControllerRef.current = null;
      activeRequestIdRef.current = null;
    } else {
      if (event.type === "finish") {
        finish.current = event;
      }
      receiveChunk({
        type: "stream_chunk",
        message_id: event.message_id,
        content: event.type === "chunk" ? event.content : null,
        is_final: event.type === "finish",
      });
    }
    return true;
  });

  // Legacy hosts deliver chunks as DOM events.
  useEventListener(
    props.host as HTMLElementNotDerivedFromRef,
    MarimoIncomingMessageEvent.TYPE,
    (e) => {
      if (props.modelId) {
        return;
      }
      const parsedMessage = ChatMessageIncomingSchema.safeParse(
        e.detail.message,
      );
      if (!parsedMessage.success) {
        return;
      }
      receiveChunk(parsedMessage.data);
    },
  );

  const editingDisabled =
    observing || Boolean(props.modelId && (props.disabled || isLoading));

  const handleDelete = (id: string) => {
    const index = messages.findIndex((message) => message.id === id);
    if (index !== -1) {
      const newMessages = messages.filter((message) => message.id !== id);
      if (props.modelId === undefined) {
        props.delete_chat_message({ index });
      }
      setMessages(newMessages);

      props.setValue(newMessages);
      if (newMessages.length === 0) {
        clearAbortState();
      }
    }
  };

  const shouldShowAttachments =
    (Array.isArray(props.allowAttachments) &&
      props.allowAttachments.length > 0) ||
    props.allowAttachments === true;

  const promptCompletions: AdditionalCompletions = {
    // sentence has to begin with '/' to trigger autocomplete
    triggerCompletionRegex: /^\/(\w+)?/,
    completions: props.prompts.map((prompt) => ({
      label: `/${prompt}`,
      displayLabel: prompt,
      apply: prompt,
    })),
  };
  const promptInputPlaceholder =
    props.prompts.length > 0
      ? "Type your message here, / for prompts"
      : "Type your message here...";

  useEffect(() => {
    // When the message length changes, scroll to the bottom
    scrollContainerRef.current?.scrollTo({
      top: scrollContainerRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages.length, scrollContainerRef]);

  const resetChatbot = () => {
    setMessages([]);
    setSubmittedPrompt(undefined);
    props.setValue([]);
    if (props.modelId === undefined) {
      props.delete_chat_history({});
    }
    clearError();
    clearAbortState();
  };

  return (
    <div
      className="flex flex-col h-full bg-(--slate-1) rounded-lg shadow border border-(--slate-6) overflow-hidden relative"
      style={{ maxHeight: props.maxHeight }}
    >
      <div className="absolute top-0 right-0 flex justify-end z-10 border border-(--slate-6) bg-inherit rounded-bl-lg">
        <Button
          aria-label="Reset chat"
          variant="text"
          size="icon"
          disabled={editingDisabled || messages.length === 0}
          onClick={resetChatbot}
        >
          <RotateCwIcon className="h-3 w-3" />
        </Button>
      </div>
      <div
        className="grow overflow-y-auto gap-4 pt-8 pb-4 px-2 flex flex-col"
        ref={scrollContainerRef}
      >
        {messages.length === 0 && (
          <div className="flex flex-col items-center justify-center h-full text-muted-foreground text-center p-4">
            <BotMessageSquareIcon className="h-12 w-12 mb-4" />
            <h3 className="text-lg font-semibold mb-2">No messages yet</h3>
            <p className="text-sm">
              Start a conversation by typing a message below.
            </p>
          </div>
        )}
        {messages.map((message, index) => {
          const textContent = message.parts
            ?.filter((p): p is TextUIPart => p.type === "text")
            .map((p) => p.text)
            .join("\n");
          const isLast = index === messages.length - 1;

          return (
            <div
              key={message.id}
              className={cn(
                "flex flex-col group gap-2",
                message.role === "user" ? "items-end" : "items-start",
              )}
            >
              <div
                className={`max-w-[80%] p-3 rounded-lg ${
                  message.role === "user"
                    ? "bg-(--sky-11) text-(--slate-1) whitespace-pre-wrap"
                    : "bg-(--slate-4) text-(--slate-12) [--muted-foreground:var(--slate-11)]"
                }`}
              >
                {renderUIMessage({
                  message,
                  isLast,
                  isActive: isLoading || observerStreaming,
                  addToolApprovalResponse:
                    isLast && !observing ? addToolApprovalResponse : undefined,
                })}
              </div>
              <div className="flex justify-end text-xs gap-2 opacity-0 group-hover:opacity-100 focus-within:opacity-100">
                <CopyClipboardIcon
                  value={textContent}
                  className="h-3 w-3"
                  buttonClassName="text-xs text-(--slate-9) hover:text-(--slate-11)"
                />
                <button
                  type="button"
                  aria-label="Delete message"
                  disabled={editingDisabled}
                  onClick={() => handleDelete(message.id)}
                  className="text-xs text-(--slate-9) hover:text-(--slate-11)"
                >
                  <Trash2Icon className="h-3 w-3 text-(--red-9)" />
                </button>
              </div>
            </div>
          );
        })}

        {isLoading && messages.at(-1)?.role !== "assistant" && (
          <div className="flex items-center justify-center mb-4">
            <Spinner size="small" />
          </div>
        )}

        {observerError && <ErrorBanner error={observerError} />}
        {error && (
          <div className="flex items-center justify-center space-x-2 mb-4">
            <ErrorBanner error={error} />
            {(!props.modelId || submittedPrompt) && (
              <Button
                variant="outline"
                size="sm"
                disabled={props.disabled || observerStreaming || isLoading}
                onClick={() =>
                  props.modelId && submittedPrompt
                    ? sendMessage({ role: "user", parts: submittedPrompt })
                    : regenerate()
                }
              >
                Retry
              </Button>
            )}
          </div>
        )}

        {abortNotice && !isLoading && !error && (
          <div className="flex justify-center py-2">
            <span className="text-xs text-muted-foreground">{abortNotice}</span>
          </div>
        )}
      </div>
      <form
        onSubmit={async (evt) => {
          evt.preventDefault();
          if (props.disabled || observerStreaming || isLoading) {
            return;
          }

          const fileParts = files ? await convertToFileUIPart(files) : [];
          const parts: UIMessage["parts"] = [
            { type: "text", text: input },
            ...fileParts,
          ];
          setSubmittedPrompt(parts);
          sendMessage({ role: "user", parts });
          if (!props.modelId) {
            resetInput();
          }
        }}
        ref={formRef}
        // oxlint-ignore-next-line -- inert is used to disable the entire form
        inert={props.disabled || (observerStreaming && !isLoading) || undefined}
        className={cn(
          "flex w-full border-t border-(--slate-6) px-2 py-1 items-center",
          props.disabled && "opacity-50 cursor-not-allowed",
        )}
      >
        {props.showConfigurationControls && (
          <ConfigPopup config={config} onChange={setConfig} />
        )}
        {props.prompts.length > 0 && (
          <PromptsPopover
            prompts={props.prompts}
            onSelect={(prompt) => {
              setInput(prompt);
              requestAnimationFrame(() => {
                const codemirrorView = codeMirrorInputRef.current?.view;
                codemirrorView?.focus();
                moveToEndOfEditor(codemirrorView);
              });
            }}
          />
        )}
        <PromptInput
          className="rounded-sm mr-2"
          placeholder={promptInputPlaceholder}
          value={input}
          inputRef={codeMirrorInputRef}
          maxHeight={props.maxHeight ? `${props.maxHeight / 2}px` : undefined}
          onChange={setInput}
          onSubmit={(_evt, newValue) => {
            if (!newValue.trim()) {
              return;
            }
            formRef.current?.requestSubmit();
          }}
          onClose={() => {
            // no-op
          }}
          additionalCompletions={promptCompletions}
        />
        {files && files.length === 1 && (
          <span
            title={files[0].name}
            className="text-sm text-(--slate-11) truncate shrink-0 w-fit max-w-24"
          >
            {files[0].name}
          </span>
        )}
        {files && files.length > 1 && (
          <span
            title={[...files].map((f) => f.name).join("\n")}
            className="text-sm text-(--slate-11) truncate shrink-0"
          >
            {files.length} files
          </span>
        )}
        {files && files.length > 0 && (
          <Button type="button" variant="text" size="sm" onClick={resetFiles}>
            <X className="size-3" />
          </Button>
        )}
        {shouldShowAttachments && (
          <>
            <Button
              type="button"
              variant="text"
              size="sm"
              onClick={() => fileInputRef.current?.click()}
            >
              <PaperclipIcon className="h-4" />
            </Button>
            <input
              type="file"
              ref={fileInputRef}
              className="hidden"
              multiple={true}
              accept={
                Array.isArray(props.allowAttachments)
                  ? props.allowAttachments.join(",")
                  : undefined
              }
              onChange={(event) => {
                if (event.target.files) {
                  setFiles([...event.target.files]);
                }
              }}
            />
          </>
        )}
        {isLoading ? (
          <Tooltip content="Stop generating">
            <Button
              aria-label="Stop generating"
              type="button"
              variant="link"
              size="xs"
              disabled={isStopping}
              onClick={stopGenerating}
              className="text-(--red-9) hover:text-(--red-11)"
            >
              <SquareIcon className="h-4 w-4 fill-current" />
            </Button>
          </Tooltip>
        ) : (
          <Button
            type="submit"
            disabled={!input}
            variant="outline"
            size="xs"
            className="text-(--slate-11)"
            aria-label="Send message"
          >
            <SendHorizontalIcon className="h-4 w-4" />
          </Button>
        )}
      </form>
    </div>
  );
};

const configDescriptions: Record<
  keyof ChatConfig,
  { min: number; max: number; description: string; step?: number }
> = {
  max_tokens: {
    min: 1,
    max: 4096,
    description: "Maximum number of tokens to generate",
  },
  temperature: {
    min: 0,
    max: 2,
    step: 0.1,
    description: "Controls randomness (0: deterministic, 2: very random)",
  },
  top_p: {
    min: 0,
    max: 1,
    step: 0.1,
    description: "Nucleus sampling: probability mass to consider",
  },
  top_k: {
    min: 1,
    max: 100,
    description:
      "Top-k sampling: number of highest probability tokens to consider",
  },
  frequency_penalty: {
    min: -2,
    max: 2,
    description: "Penalizes frequent tokens (-2: favor, 2: avoid)",
  },
  presence_penalty: {
    min: -2,
    max: 2,
    description: "Penalizes new tokens (-2: favor, 2: avoid)",
  },
};

const ConfigPopup: React.FC<{
  config: ChatConfig;
  onChange: (newConfig: ChatConfig) => void;
}> = ({ config, onChange }) => {
  const [open, setOpen] = useState(false);

  const handleChange = (key: keyof ChatConfig, value: number | null) => {
    // NaN represents an empty field, treat as null
    const normalizedValue =
      value === null || Number.isNaN(value) ? null : value;
    let finalValue: number | null = normalizedValue;

    if (finalValue !== null) {
      const { min, max } = configDescriptions[key];
      const clampedValue = Math.max(min, Math.min(max, finalValue));
      finalValue = clampedValue;
    }

    const newConfig = { ...config, [key]: finalValue };
    onChange(newConfig);
  };

  const handleKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "Enter") {
      event.preventDefault();
      setOpen(false);
    }
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip content="Configuration">
        <PopoverTrigger asChild={true}>
          <Button
            variant="outline"
            size="sm"
            className="border-none shadow-none hover:bg-transparent"
          >
            <SettingsIcon className="h-3 w-3" />
          </Button>
        </PopoverTrigger>
      </Tooltip>
      <PopoverContent className="w-70 border">
        <div className="grid gap-3">
          <h4 className="font-bold leading-none">Configuration</h4>
          {Objects.entries(config).map(([key, value]) => (
            <div key={key} className="grid grid-cols-3 items-center gap-1">
              <Label
                htmlFor={key}
                className="flex w-full justify-between col-span-3 align-end"
              >
                {Strings.startCase(key)}
                <Tooltip
                  delayDuration={200}
                  side="top"
                  content={
                    <div className="text-xs flex flex-col">
                      {configDescriptions[key].description}
                    </div>
                  }
                >
                  <HelpCircleIcon
                    className={
                      "h-3 w-3 cursor-help text-muted-foreground hover:text-foreground"
                    }
                  />
                </Tooltip>
              </Label>
              <NumberField
                id={key}
                aria-label={key}
                value={value ?? Number.NaN}
                placeholder={"null"}
                minValue={configDescriptions[key].min}
                maxValue={configDescriptions[key].max}
                step={configDescriptions[key].step ?? 1}
                onChange={(num) => handleChange(key, num)}
                onKeyDown={handleKeyDown}
                className="col-span-3"
              />
            </div>
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
};

const PromptsPopover: React.FC<{
  prompts: string[];
  onSelect: (prompt: string) => void;
}> = ({ prompts, onSelect }) => {
  const [isPopoverOpen, setIsPopoverOpen] = useState(false);
  const [selectedPrompt, setSelectedPrompt] = useState("");

  const handleSelection = (prompt: string) => {
    const variableRegex = /{{(\w+)}}/g;
    const matches = [...prompt.matchAll(variableRegex)];

    if (matches.length > 0) {
      setSelectedPrompt(prompt);
      setIsPopoverOpen(true);
    } else {
      onSelect(prompt);
    }
  };

  return (
    <Popover open={isPopoverOpen} onOpenChange={setIsPopoverOpen}>
      <PopoverAnchor>
        <DropdownMenu>
          <Tooltip content="Select a prompt">
            <DropdownMenuTrigger asChild={true}>
              <Button
                variant="outline"
                size="sm"
                className="border-none shadow-none hover:bg-transparent"
              >
                <ChatBubbleIcon className="h-3 w-3" />
              </Button>
            </DropdownMenuTrigger>
          </Tooltip>
          <DropdownMenuContent
            side="right"
            align="end"
            // To prevent focus back on button
            onCloseAutoFocus={(e) => e.preventDefault()}
            className="w-64 max-h-96 overflow-y-auto"
          >
            {prompts.map((prompt, index) => (
              <DropdownMenuItem
                key={index}
                onSelect={() => handleSelection(prompt)}
                className="whitespace-normal text-left"
              >
                {prompt}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </PopoverAnchor>

      <PopoverContent side="right" align="end" className="min-w-80 px-2">
        <PromptVariablesForm
          key={selectedPrompt}
          prompt={selectedPrompt}
          onClose={() => setIsPopoverOpen(false)}
          onSelect={onSelect}
        />
      </PopoverContent>
    </Popover>
  );
};

const PromptVariablesForm: React.FC<{
  prompt: string;
  onClose: () => void;
  onSelect: (prompt: string) => void;
}> = ({ prompt, onClose, onSelect }) => {
  const [variables, setVariables] = useState<{ [key: string]: string }>(() => {
    const variableRegex = /{{(\w+)}}/g;
    const matches = [...prompt.matchAll(variableRegex)];
    const initialVariables = matches.reduce<{ [key: string]: string }>(
      (acc, match) => {
        acc[match[1]] = "";
        return acc;
      },
      {},
    );
    return initialVariables;
  });

  const handleVariableChange = (variable: string, value: string) => {
    setVariables((prev) => ({ ...prev, [variable]: value }));
  };

  const replacedPrompt = prompt.replaceAll(
    /{{(\w+)}}/g,
    (_, key) => variables[key] || `{{${key}}}`,
  );
  const isSubmitDisabled = Object.values(variables).some(
    (value) => value == null || value.trim() === "",
  );

  const handleSubmit = () => {
    onSelect(replacedPrompt);
    onClose();
  };

  return (
    <div className="grid gap-4">
      {Object.entries(variables).map(([key, value], index) => (
        <div key={key} className="grid grid-cols-4 items-center gap-2">
          <Label htmlFor={key} className="font-semibold text-base">
            {key}
          </Label>
          <Input
            id={key}
            value={value}
            onChange={(e) => handleVariableChange(key, e.target.value)}
            rootClassName="col-span-3 w-full"
            className="m-0"
            placeholder={`Enter value for ${key}`}
            autoFocus={index === 0}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !isSubmitDisabled) {
                handleSubmit();
              }
            }}
          />
        </div>
      ))}
      <div className="grid gap-2 prose dark:prose-invert">
        <blockquote className="text-sm">{replacedPrompt}</blockquote>
      </div>
      <Button onClick={handleSubmit} size="xs" disabled={isSubmitDisabled}>
        Submit
      </Button>
    </div>
  );
};
