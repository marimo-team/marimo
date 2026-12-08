/* Copyright 2026 Marimo. All rights reserved. */
import { idempotencyKey, type NotebookClient } from "@marimo-team/client";
import {
  JsonValue,
  type ModelPayloadMessage,
} from "@marimo-team/client/protocol";
import { z } from "zod";

const RPC_CONTRACT = "marimo.rpc.v1";
const contract = z.literal(RPC_CONTRACT);
const rpcEnvelope = z.object({ contract });
const rpcReply = z.discriminatedUnion("type", [
  z.object({ contract, type: z.literal("result"), value: JsonValue }),
  z.object({
    contract,
    type: z.literal("error"),
    code: z.string(),
    message: z.string(),
  }),
]);

export class ModelRpcError extends Error {
  public readonly code: string;

  public constructor(code: string, message: string) {
    super(message);
    this.name = "ModelRpcError";
    this.code = code;
  }
}

export function createModelRpc(
  target: (
    id: string,
    contract: string,
  ) => Partial<Pick<NotebookClient, "sendModel">> | undefined,
) {
  const pending = new Map<
    string,
    Pick<PromiseWithResolvers<JsonValue>, "resolve" | "reject"> & { id: string }
  >();

  function fail(key: string, error: unknown) {
    const call = pending.get(key);
    pending.delete(key);
    call?.reject(error);
  }

  return {
    async call(
      id: string,
      contract: string,
      name: string,
      args: Record<string, JsonValue>,
    ): Promise<JsonValue> {
      const client = target(id, contract);
      const sendModel = client?.sendModel?.bind(client);
      if (!sendModel) {
        throw new Error("Model messaging is unavailable");
      }
      const key = idempotencyKey();
      const { promise, resolve, reject } = Promise.withResolvers<JsonValue>();
      // The stream can deliver the result before the request is acknowledged.
      pending.set(key, { id, resolve, reject });
      void (async () => {
        try {
          const result = await sendModel(
            id,
            {
              message: {
                contract: RPC_CONTRACT,
                type: "call",
                function: name,
                args,
              },
            },
            { idempotencyKey: key },
          );
          if (!result.ok) {
            fail(key, new Error(result.problem.detail ?? result.problem.title));
          }
        } catch (error) {
          fail(key, error);
        }
      })();
      return promise;
    },
    receive({ message, request_id: key }: ModelPayloadMessage) {
      if (!key) {
        return;
      }
      const call = pending.get(key);
      if (
        call?.id !== message.id ||
        !rpcEnvelope.safeParse(message.payload).success
      ) {
        return;
      }
      const reply = rpcReply.safeParse(message.payload);
      if (!reply.success) {
        fail(key, new Error("Invalid model RPC reply"));
      } else if (reply.data.type === "error") {
        fail(key, new ModelRpcError(reply.data.code, reply.data.message));
      } else {
        pending.delete(key);
        call.resolve(reply.data.value);
      }
    },
    forget(id: string) {
      for (const [key, call] of pending) {
        if (call.id === id) {
          fail(key, new Error("Model was removed"));
        }
      }
    },
    reset() {
      for (const key of pending.keys()) {
        fail(
          key,
          new Error(
            "Model connection ended. The function may have run and its outcome is unknown.",
          ),
        );
      }
    },
  };
}
