/* Copyright 2026 Marimo. All rights reserved. */

import { z } from "zod";
import { notebookExtensions } from "../operations.ts";
import * as Protocol from "../protocol.ts";
import type { NotebookKind } from "../kinds.ts";
import {
  below,
  bindNotebookExtension,
  type CallTarget,
  type ClientOptions,
  type ExtensionId,
  type MutationOptions,
  type OperationCall,
  type OperationsBelow,
  type ProblemOf,
  request,
  type Result,
  type ResultOf,
  type Target,
} from "../request.ts";
import { NotebookEvents, type NotebookEventsOptions } from "./events.ts";

/** How a `NotebookClient` reaches and authenticates with its host. */
export type NotebookClientOptions = ClientOptions;

export type WidgetRpcs = Record<
  string,
  {
    readonly args: z.ZodType<Record<string, unknown>>;
    readonly result: z.ZodType;
  }
>;

export interface WidgetContract<
  Config,
  State extends z.ZodRawShape,
  Rpcs extends WidgetRpcs = Record<never, never>,
> {
  readonly id: string;
  readonly config: z.ZodType<Config>;
  readonly state: z.ZodObject<State>;
  /** Payload of model.posted messages sent to live views. */
  readonly messages?: z.ZodType;
  readonly rpcs?: Rpcs;
}

type BoundRpcs<Rpcs extends WidgetRpcs> = {
  readonly [Name in keyof Rpcs]: (
    args: z.input<Rpcs[Name]["args"]>,
    options?: MutationOptions,
  ) => Promise<z.output<Rpcs[Name]["result"]>>;
};

// Keep validation and normalization, but let Python supply omitted defaults
// even in nested arguments such as table search filters.
function suppliedFields(input: unknown, parsed: unknown): unknown {
  if (input === parsed) {
    return parsed;
  }
  if (Array.isArray(input) && Array.isArray(parsed)) {
    return parsed.map((value, i) => suppliedFields(input[i], value));
  }
  if (z.util.isObject(input) && z.util.isObject(parsed)) {
    return Object.fromEntries(
      Object.entries(parsed)
        .filter(
          ([key]) => Object.hasOwn(input, key) && input[key] !== undefined,
        )
        .map(([key, value]) => [key, suppliedFields(input[key], value)]),
    );
  }
  return parsed;
}

/** Bind exactly the names declared by the widget, with validation at both ends. */
function bindWidgetRpcs<Rpcs extends WidgetRpcs>(
  rpcs: Rpcs | undefined,
  call: (
    name: string,
    args: Protocol.ModelCallRequest,
    options?: MutationOptions,
  ) => Promise<ResultOf<"model.call">>,
): BoundRpcs<Rpcs> {
  return Object.fromEntries(
    Object.entries<WidgetRpcs[string]>(rpcs ?? {}).map(([name, rpc]) => [
      name,
      async (args: unknown, options?: MutationOptions) => {
        const parsed = rpc.args.parse(args);
        const reply = await call(
          name,
          Protocol.ModelCallRequest.parse(suppliedFields(args, parsed)),
          options,
        );
        if (!reply.ok) {
          throw new Error(reply.problem.detail ?? reply.problem.title, {
            cause: reply.problem,
          });
        }
        return rpc.result.parse(reply.data);
      },
    ]),
  ) as BoundRpcs<Rpcs>;
}

function patchSchema<State extends z.ZodRawShape>(state: State) {
  return z.strictObject(state).exactPartial();
}

type WidgetPatch<State extends z.ZodRawShape> = ReturnType<
  typeof patchSchema<State>
>;

export interface WidgetModel<
  Config,
  State extends z.ZodRawShape,
  Rpcs extends WidgetRpcs = Record<never, never>,
> {
  readonly id: Protocol.ModelId;
  readonly config: Config;
  readonly state: z.output<z.ZodObject<State>>;
  readonly rpcs: BoundRpcs<Rpcs>;
  patch(
    changes: Extract<
      z.input<WidgetPatch<State>>,
      Protocol.ModelWriteRequest["state"]
    >,
    options?: MutationOptions,
  ): Promise<
    Result<
      Omit<Protocol.ModelWriteResponse, "state"> & {
        state: Partial<z.output<WidgetPatch<State>>>;
      },
      ProblemOf<"model.write">
    >
  >;
}

/** Options for a request the host may need decisions for. */
interface DecisionOptions extends MutationOptions {
  /** Answers to the decisions a `decision-required` problem asked for. */
  readonly decisions?: Readonly<Record<string, string>>;
}

/** Options for saving a notebook. */
interface SaveOptions extends DecisionOptions {
  /** The document etag the client last read. A different etag is a conflict. */
  readonly ifMatch?: string;
}

type Scope = "/notebooks/{notebook_id}";

type NotebookOperationId = OperationsBelow<Scope> | ExtensionId;

/**
 * A notebook operation as one message, the parts of its request without a URL.
 *
 * `unstable_NotebookCall` is any notebook operation, and
 * `unstable_NotebookCall<"notebook.edit">` is one. Header names are lowercase.
 *
 * @experimental The shape may change while transports other than HTTP settle.
 */
export type unstable_NotebookCall<
  Id extends NotebookOperationId = NotebookOperationId,
> = OperationCall<Id>;

/** The notebook's operations, sent to whichever target the client was given. */
class NotebookOperations {
  readonly #target: Target<Scope> | CallTarget<Scope>;

  public constructor(target: Target<Scope> | CallTarget<Scope>) {
    this.#target = target;
  }

  public get extensions() {
    const target = this.#target;
    return notebookExtensions(
      "send" in target
        ? bindNotebookExtension(target)
        : bindNotebookExtension(target.url, target.client),
    );
  }

  /** Rename or move the notebook. */
  public update(
    changes: Protocol.UpdateNotebookRequest,
    options?: MutationOptions,
  ): Promise<ResultOf<"notebook.update">> {
    return this.#send("notebook.update", { body: changes, options });
  }

  /** Delete the notebook. */
  public delete(
    options?: MutationOptions,
  ): Promise<ResultOf<"notebook.delete">> {
    return this.#send("notebook.delete", { options });
  }

  /** Ask the host for a URL that opens the notebook for people. */
  public open(options?: MutationOptions): Promise<ResultOf<"notebook.open">> {
    return this.#send("notebook.open", { options });
  }

  /** Apply changes to the document as one unit. */
  public edit(
    changes: readonly Protocol.Change[],
    options?: MutationOptions,
  ): Promise<ResultOf<"notebook.edit">> {
    return this.#send("notebook.edit", {
      body: { changes: [...changes] },
      options,
    });
  }

  /**
   * Validate a snapshot and bind writes and calls to its model ID. A write returns
   * the confirmed fields and leaves the snapshot unchanged.
   */
  public model<
    Config,
    State extends z.ZodRawShape,
    Rpcs extends WidgetRpcs = Record<never, never>,
  >(
    record: Protocol.Model,
    contract: WidgetContract<Config, State, Rpcs>,
  ): WidgetModel<Config, State, Rpcs> {
    if (record.contract !== contract.id) {
      throw new Error(`Expected ${contract.id}, got ${record.contract}`);
    }
    const { id } = record;
    const patch = patchSchema(contract.state.shape);
    return {
      id,
      config: contract.config.parse(record.config),
      state: contract.state.parse(record.state),
      rpcs: bindWidgetRpcs(contract.rpcs, (name, args, options) =>
        this.#send("model.call", {
          params: { model_id: id, function: name },
          body: args,
          options,
        }),
      ),
      patch: async (changes, options) => {
        // Zod can add defaults for omitted fields. Send only the caller's fields.
        patch.parse(changes);
        const fields = Object.keys(changes);
        const result = await this.writeModel(id, { state: changes }, options);
        if (!result.ok) {
          return result;
        }
        const confirmed = result.data.state;
        for (const key of fields) {
          if (!Object.hasOwn(confirmed, key)) {
            throw new Error(`Missing confirmed field: ${key}`);
          }
        }
        const parsed = patch.parse(confirmed);
        const state: Partial<typeof parsed> = {};
        for (const key in parsed) {
          if (Object.hasOwn(confirmed, key)) {
            state[key] = parsed[key];
          }
        }
        return { ...result, data: { ...result.data, state } };
      },
    };
  }

  /** Resolve when the runtime confirms all requested model fields. */
  public writeModel(
    modelId: Protocol.ModelId,
    write: Protocol.ModelWriteRequest,
    options?: MutationOptions,
  ): Promise<ResultOf<"model.write">> {
    return this.#send("model.write", {
      params: { model_id: modelId },
      body: write,
      options,
    });
  }

  /** Resolve once the runtime queue accepts the message. */
  public sendModelMessage(
    modelId: Protocol.ModelId,
    message: Protocol.ModelSendRequest,
    options?: MutationOptions,
  ): Promise<ResultOf<"model.send">> {
    return this.#send("model.send", {
      params: { model_id: modelId },
      body: message,
      options,
    });
  }

  /** Publish a custom event on the notebook stream. */
  public emit(
    event: Protocol.EmitRequest,
    options?: MutationOptions,
  ): Promise<ResultOf<"notebook.emit">> {
    return this.#send("notebook.emit", { body: event, options });
  }

  /** Write the document to the notebook's store. */
  public save(options?: SaveOptions): Promise<ResultOf<"notebook.save">> {
    return this.#send("notebook.save", {
      body: { decisions: options?.decisions },
      headers: { "if-match": options?.ifMatch },
      options,
    });
  }

  /** Start a runtime for the notebook. */
  public start(options?: DecisionOptions): Promise<ResultOf<"runtime.start">> {
    return this.#send("runtime.start", {
      body: { decisions: options?.decisions },
      options,
    });
  }

  /** Stop the notebook's runtime. */
  public stop(options?: MutationOptions): Promise<ResultOf<"runtime.stop">> {
    return this.#send("runtime.stop", { options });
  }

  /** Restart the notebook's runtime. */
  public restart(
    options?: MutationOptions,
  ): Promise<ResultOf<"runtime.restart">> {
    return this.#send("runtime.restart", { options });
  }

  /**
   * Run notebook cells.
   *
   * The notebook's execution settings determine which dependent cells also run.
   * Follow the notebook stream for progress and results.
   */
  public run({
    cells,
    ...options
  }: Protocol.RunRequest & MutationOptions): Promise<ResultOf<"runtime.run">> {
    return this.#send("runtime.run", { body: { cells }, options });
  }

  /**
   * Execute Python code.
   *
   * The code can use the notebook's current values. Assignments stay local to
   * this call, but changes to shared objects persist.
   *
   * On marimo hosts, `marimo._code_mode.get_context()` provides access to
   * cells, captured outputs, and notebook editing methods.
   * Follow the notebook stream for progress and results.
   */
  public execute({
    code,
    ...options
  }: Protocol.ExecuteRequest & MutationOptions): Promise<
    ResultOf<"runtime.execute">
  > {
    return this.#send("runtime.execute", { body: { code }, options });
  }

  /** Answer one pending input. Acceptance does not imply execution resumed. */
  public input(
    inputId: Protocol.ItemId,
    reply: Protocol.InputReplyRequest,
    options?: MutationOptions,
  ): Promise<ResultOf<"input.reply">> {
    return this.#send("input.reply", {
      params: { input_id: inputId },
      body: reply,
      options,
    });
  }

  /** Interrupt active work and end queued runs in the notebook's runtime. */
  public interrupt(
    options?: MutationOptions,
  ): Promise<ResultOf<"runtime.interrupt">> {
    return this.#send("runtime.interrupt", { options });
  }

  /** Cancel one run without affecting other runs. */
  public cancel({
    runId,
    ...options
  }: { readonly runId: Protocol.Run["id"] } & MutationOptions): Promise<
    ResultOf<"runtime.cancel">
  > {
    return this.#send("runtime.cancel", {
      params: { run_id: runId },
      options,
    });
  }

  #send<Id extends OperationsBelow<Scope>>(
    id: Id,
    call: Parameters<typeof request<Scope, Id>>[2],
  ) {
    return request(this.#target, id, call);
  }
}

/**
 * A client for one notebook.
 *
 * Requests go to URLs below the notebook's URL and keep its query string.
 */
export class NotebookClient extends NotebookOperations {
  readonly #url: URL;
  readonly #options: NotebookClientOptions;

  public constructor(url: string | URL, init: NotebookClientOptions = {}) {
    const notebook = new URL(url);
    super({ url: notebook, prefix: "/notebooks/{notebook_id}", client: init });
    this.#url = notebook;
    this.#options = init;
  }

  /**
   * A client whose requests go to `send` as calls rather than over HTTP.
   *
   * `send` delivers each call and resolves with the host's reply, a status
   * and a body. Replies are validated as HTTP responses are. The client has
   * no URL, so it has no `url` or `events`.
   *
   * @experimental The shape may change while transports other than HTTP settle.
   */
  public static unstable_over(
    send: (call: unstable_NotebookCall) => Promise<unknown>,
    { notebookId }: { readonly notebookId: string },
  ): Omit<NotebookClient, "url" | "events"> {
    return new NotebookOperations({
      // SAFETY: `request` builds each message from its operation's table
      // entry. Its params fill the path's placeholders, its headers are the
      // entry's headers in lowercase, and its body is parsed by the entry's
      // schema, which is the shape `unstable_NotebookCall` gives that
      // operation. The tests check the message for each method.
      send: (message) => send(message as unstable_NotebookCall),
      prefix: "/notebooks/{notebook_id}",
      params: { notebook_id: notebookId },
    });
  }

  /**
   * The notebook's URL, such as `…/api/marimo/v1/notebooks/n1`.
   *
   * Each read returns a copy, so changing it does not redirect requests.
   */
  public get url(): URL {
    return new URL(this.#url);
  }

  /**
   * Follow the notebook's stream.
   *
   * The stream is served below the notebook's URL over server-sent events,
   * and shares this client's options.
   */
  public events<const K extends string = NotebookKind>(
    options: Omit<NotebookEventsOptions<K>, keyof ClientOptions> = {},
  ): NotebookEvents<K> {
    return new NotebookEvents<K>(below(this.#url, "/events"), {
      ...this.#options,
      ...options,
    });
  }
}
