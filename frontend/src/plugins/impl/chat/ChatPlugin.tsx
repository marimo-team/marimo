/* Copyright 2026 Marimo. All rights reserved. */

import { Chat, type ChatValue } from "@marimo-team/client/widgets/chat";
import type { UIMessage } from "ai";
import React, { Suspense } from "react";
import { z } from "zod";
import { getWidgetModelId, WidgetModel } from "@/plugins/core/WidgetModel";
import { createPlugin } from "@/plugins/core/builder";
import { rpc } from "@/plugins/core/rpc";
import { Arrays } from "@/utils/arrays";
import {
  type CancelPromptRequest,
  type SendMessageRequest,
  isUIMessage,
  toChatValue,
  withContent,
} from "./types";

const LazyChatbot = React.lazy(() =>
  import("./chat-ui").then((m) => ({ default: m.Chatbot })),
);

// oxlint-disable-next-line typescript/consistent-type-definitions
export type PluginFunctions = {
  get_chat_history: (req: {}) => Promise<{ messages: UIMessage[] }>;
  delete_chat_history: (req: {}) => Promise<null>;
  delete_chat_message: (req: { index: number }) => Promise<null>;
  send_prompt: (req: SendMessageRequest) => Promise<unknown>;
  cancel_prompt: (req: CancelPromptRequest) => Promise<null>;
};

const messageSchema = z.array(
  z.object({
    id: z.string(),
    role: z.enum(["system", "user", "assistant"]),
    content: z.string().nullable(),
    parts: z.array(z.any()),
    metadata: z.any().optional(),
  }),
);

const configSchema = z.object({
  max_tokens: z.number().nullable(),
  temperature: z.number().nullable(),
  top_p: z.number().nullable(),
  top_k: z.number().nullable(),
  frequency_penalty: z.number().nullable(),
  presence_penalty: z.number().nullable(),
});

export const ChatPlugin = createPlugin<ChatValue>("marimo-chatbot")
  .withData(
    z.object({
      prompts: z.array(z.string()).default(Arrays.EMPTY),
      showConfigurationControls: z.boolean(),
      maxHeight: z.number().optional(),
      config: configSchema,
      allowAttachments: z.union([z.boolean(), z.string().array()]),
      disabled: z.boolean().default(false),
    }),
  )
  .withFunctions<PluginFunctions>({
    get_chat_history: rpc.input(z.object({})).output(
      z.object({
        messages: messageSchema,
      }),
    ),
    delete_chat_history: rpc.input(z.object({})).output(z.null()),
    delete_chat_message: rpc
      .input(z.object({ index: z.number() }))
      .output(z.null()),
    send_prompt: rpc
      .input(
        z.object({
          request_id: z.string(),
          messages: messageSchema,
          config: configSchema,
        }),
      )
      .output(z.unknown()),
    cancel_prompt: rpc
      .input(z.object({ request_id: z.string() }))
      .output(z.null()),
  })
  .renderer((props) => {
    const id = getWidgetModelId(props.host);
    return (
      <Suspense>
        {id ? (
          <WidgetModel
            key={id}
            contract={Chat}
            id={id}
            plugin={props}
            fallback={null}
          >
            {({ config, value, writable, setValue, rpcs }) => (
              <LazyChatbot
                send_prompt={({ messages, ...args }) =>
                  rpcs.send_prompt({ ...args, ...toChatValue(messages) })
                }
                cancel_prompt={rpcs.cancel_prompt}
                modelId={id}
                replyTo={value.reply_to}
                host={props.host}
                prompts={config.prompts ?? Arrays.EMPTY}
                config={config.config}
                showConfigurationControls={
                  config["show-configuration-controls"]
                }
                allowAttachments={config["allow-attachments"]}
                maxHeight={config["max-height"]}
                disabled={!writable || config.disabled}
                value={
                  value.messages.every(isUIMessage)
                    ? value.messages
                    : Arrays.EMPTY
                }
                setValue={(messages, replyTo) =>
                  setValue({
                    ...toChatValue(messages),
                    ...(replyTo && { reply_to: replyTo }),
                  })
                }
              />
            )}
          </WidgetModel>
        ) : (
          <LazyChatbot
            {...props.data}
            {...props.functions}
            send_prompt={({ messages, ...args }) =>
              props.functions.send_prompt({
                ...args,
                messages: messages.map(withContent),
              })
            }
            value={
              props.value?.messages.every(isUIMessage)
                ? props.value.messages
                : Arrays.EMPTY
            }
            setValue={(messages) => props.setValue(toChatValue(messages))}
            host={props.host}
          />
        )}
      </Suspense>
    );
  });
