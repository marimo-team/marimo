/* Copyright 2026 Marimo. All rights reserved. */
/* oxlint-disable typescript/no-explicit-any */

import { useEffect, useRef, useState } from "react";
import useEvent from "react-use-event-hook";
import { z } from "zod";
import { MarimoIncomingMessageEvent } from "@/core/dom/events";
import {
  type HTMLElementNotDerivedFromRef,
  useEventListener,
} from "@/hooks/useEventListener";
import { createPlugin } from "@/plugins/core/builder";
import { rpc } from "@/plugins/core/rpc";
import { isTrustedVirtualFileUrl } from "@/plugins/core/trusted-url";
import type { IPluginProps } from "@/plugins/types";
import { Logger } from "@/utils/Logger";
import { EventBuffer, extractBuffers, MessageSchema } from "./utils";

interface BokehDocument {
  create_json_patch: (events: unknown[]) => unknown;
  apply_json_patch: (content: unknown, buffers: ArrayBuffer[]) => void;
  on_change: (callback: (event: unknown) => void) => void;
  _all_models: Map<string, unknown>;
}

interface RenderItems {
  roots: Record<string, HTMLElement | null>;
  [key: string]: unknown;
}

declare global {
  interface Window {
    // Set by Panel >= 1.10 while its bootstrap script loads resources
    __panel_bootstrap__?: Promise<void> | null;
    Bokeh: {
      embed: {
        embed_items_notebook: (
          docs_json: Record<string, unknown>,
          render_items: unknown[],
        ) => Promise<void>;
      };
      index: {
        get_by_id: (id: string) => { model: { document: BokehDocument } };
      };
      protocol: {
        Message: {
          create: (
            type: string,
            metadata: Record<string, unknown>,
            content: unknown,
          ) => Record<string, unknown>;
        };
        Receiver: new () => {
          consume: (data: ArrayBuffer | string) => void;
          message: {
            content: {
              events?: {
                model?: { id?: string };
              }[];
              [key: string]: unknown;
            };
            buffers: ArrayBuffer[];
          } | null;
        };
      };
    };
  }
}

interface PanelData {
  extensionUrl: string | null;
  extensionReloadUrl?: string | null;
  docs_json: Record<string, unknown>;
  render_json: {
    roots: Record<string, string>;
    [key: string]: unknown;
  };
}

type T = Record<string, unknown>;

// oxlint-disable-next-line typescript/consistent-type-definitions
type PluginFunctions = {
  send_to_widget: (req: {
    message?: unknown;
    buffers?: unknown;
  }) => Promise<null | undefined>;
};

export const PanelPlugin = createPlugin<T>("marimo-panel")
  .withData(
    z.object({
      extensionUrl: z.string().nullable(),
      extensionReloadUrl: z.string().nullable().optional(),
      docs_json: z.record(z.string(), z.unknown()),
      render_json: z
        .object({
          roots: z.record(z.string(), z.string()),
        })
        .catchall(z.unknown()),
    }),
  )
  .withFunctions<PluginFunctions>({
    send_to_widget: rpc
      .input(
        z.object({
          message: z.unknown(),
          buffers: z.array(z.string()),
        }),
      )
      .output(z.null().optional()),
  })
  .renderer((props) => <PanelSlot {...props} />);

function isBokehLoaded() {
  return window.Bokeh != null;
}

function waitForBokeh(): Promise<void> {
  return new Promise((resolve) => {
    if (isBokehLoaded()) {
      resolve();
      return;
    }
    const interval = setInterval(() => {
      if (isBokehLoaded()) {
        clearInterval(interval);
        resolve();
      }
    }, 10);
  });
}

/**
 * Append a `<script src>` for the bokeh/panel extension and resolve once it
 * has loaded its resources.
 *
 * The URL must be a marimo virtual file path; anything else (e.g. an
 * attacker-controlled URL injected via a raw `<marimo-panel>` element in a
 * markdown cell) is refused.
 */
export function loadPanelExtension(extensionUrl: string | null): Promise<void> {
  if (!extensionUrl) {
    return Promise.resolve();
  }
  if (!isTrustedVirtualFileUrl(extensionUrl)) {
    const message = `Refusing to load Panel extension from untrusted URL: ${String(
      extensionUrl,
    )}`;
    Logger.error(message);
    return Promise.reject(new Error(message));
  }
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = extensionUrl;
    script.addEventListener("load", () => {
      // The script registers its bootstrap synchronously, so it is
      // available (or already settled) once the script has run.
      const bootstrap = window.__panel_bootstrap__;
      Promise.resolve(bootstrap)
        .then(() => waitForBokeh())
        .then(resolve, reject);
    });
    script.addEventListener("error", () =>
      reject(new Error(`Failed to load Panel extension ${extensionUrl}`)),
    );
    document.head.append(script);
  });
}

// Panel outputs share one BokehJS instance per page, keyed by the URL of the
// full bundle each output was rendered with.
const loadedExtensions = new Map<string, Promise<void>>();
let bokehBootstrap: Promise<void> | null = null;

/**
 * Ensure the Panel extension required by an output is loaded.
 *
 * The first output loads the full bundle, which bootstraps BokehJS. An
 * output rendered after further extensions were enabled carries a
 * different bundle, for which only the reload bundle (the extensions,
 * without BokehJS itself) is loaded on top, after the bootstrap settled.
 * Loading BokehJS twice would register those extensions with a second,
 * unused Bokeh instance.
 */
export function ensurePanelExtension(
  extensionUrl: string | null,
  reloadUrl: string | null | undefined,
): Promise<void> {
  if (!extensionUrl) {
    return waitForBokeh();
  }
  const existing = loadedExtensions.get(extensionUrl);
  if (existing) {
    return existing;
  }
  let promise: Promise<void>;
  if (bokehBootstrap === null && !isBokehLoaded()) {
    promise = loadPanelExtension(extensionUrl);
    bokehBootstrap = promise;
  } else {
    promise = (bokehBootstrap ?? Promise.resolve())
      .catch(() => undefined)
      .then(() => loadPanelExtension(reloadUrl ?? null));
  }
  loadedExtensions.set(extensionUrl, promise);
  promise.catch((error) => {
    Logger.error("Failed to load Panel extension", error);
    loadedExtensions.delete(extensionUrl);
    if (bokehBootstrap === promise) {
      bokehBootstrap = null;
    }
  });
  return promise;
}

export function resetPanelExtensionsForTesting(): void {
  loadedExtensions.clear();
  bokehBootstrap = null;
}

const PanelSlot = (props: Props) => {
  const { data, functions, host } = props;
  const {
    extensionUrl,
    extensionReloadUrl,
    docs_json: docsJson,
    render_json: renderJson,
  } = data;
  const ref = useRef<HTMLDivElement>(null);
  const rootModelIdRef = useRef<string | null>(null);
  const receiverRef = useRef<InstanceType<
    typeof window.Bokeh.protocol.Receiver
  > | null>(null);
  const [loaded, setLoaded] = useState<boolean>(false);
  const [rendered, setRendered] = useState<string | null>(null);
  const eventBufferRef = useRef<EventBuffer<unknown> | null>(null);

  const processEvents = useEvent(() => {
    const events = eventBufferRef.current?.getAndClear() ?? [];
    if (events.length === 0) {
      return;
    }

    // Use the event's own document — it is always current, even when
    // DynamicMap/HoloViews has replaced the document after embedding.
    const firstEvent = events.at(0);
    if (!isDocumentEvent(firstEvent)) {
      return;
    }
    const doc = firstEvent.document;

    // Keep only events that belong to this document
    const sameDocEvents = events.filter(
      (ev) => isDocumentEvent(ev) && ev.document === doc,
    );

    const patch = doc.create_json_patch(sameDocEvents);
    const message = window.Bokeh.protocol.Message.create(
      "PATCH-DOC",
      {},
      patch,
    );
    const buffers: ArrayBuffer[] = [];
    message.content = extractBuffers(message.content, buffers);
    functions.send_to_widget({ message, buffers }).catch((error) => {
      Logger.warn("Failed to send Panel event to backend", error);
    });
  });

  useEffect(() => {
    const buffer = new EventBuffer(processEvents);
    eventBufferRef.current = buffer;
    return () => {
      buffer.dispose();
      eventBufferRef.current = null;
    };
  }, [processEvents]);

  // Load the bokeh extension
  useEffect(() => {
    let cancelled = false;
    ensurePanelExtension(extensionUrl, extensionReloadUrl).then(
      () => {
        if (!cancelled) {
          setLoaded(true);
        }
      },
      // Already logged; without BokehJS there is nothing to render
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [extensionUrl, extensionReloadUrl]);

  // Listen for incoming messages
  useEventListener(
    host as HTMLElementNotDerivedFromRef,
    MarimoIncomingMessageEvent.TYPE,
    (e) => {
      if (e.detail.message == null) {
        return;
      }

      const message = MessageSchema.parse(e.detail.message);
      const buffers = e.detail.buffers;
      const receiver = receiverRef.current;

      if (!receiver) {
        return;
      }

      const content = message.content;
      if (content !== null && typeof message.content !== "string") {
        // Handle ACK messages
        if (eventBufferRef.current && eventBufferRef.current.size() > 0) {
          processEvents();
        }
        return;
      }

      const doc = getDoc(rootModelIdRef.current);
      if (!doc) {
        return;
      }

      if (buffers && buffers.length > 0) {
        // Check if we already have an ArrayBuffer
        const buffer = buffers[0];
        if (buffer instanceof ArrayBuffer) {
          receiver.consume(buffer);
        } else if (buffer.buffer instanceof ArrayBuffer) {
          // If we have an ArrayBufferView, use its buffer
          receiver.consume(buffer.buffer);
        }
      } else if (content && typeof content === "string") {
        receiver.consume(content);
      } else {
        return;
      }

      const commMessage = receiver.message;
      if (commMessage != null && Object.keys(commMessage.content).length > 0) {
        if (commMessage.content.events !== undefined) {
          commMessage.content.events = commMessage.content.events.filter(
            (e) => e?.model?.id && doc._all_models.has(e.model.id),
          );
        }
        doc.apply_json_patch(commMessage.content, commMessage.buffers);
      }
    },
  );

  // Embed the items on the first render
  useEffect(() => {
    const docId = Object.keys(docsJson)[0];

    // Skip if not loaded or already rendered
    if (!loaded || rendered === docId) {
      return;
    }

    const embedItems = async () => {
      const renderItem: RenderItems = {
        ...renderJson,
        roots: {},
      };
      for (const modelId of Object.keys(renderJson.roots)) {
        const rootId = renderJson.roots[modelId];
        if (ref.current) {
          const el = ref.current.querySelector(`#${rootId}`);
          renderItem.roots[modelId] = el as HTMLElement | null;
        }
      }
      const modelId = Object.keys(renderItem.roots)[0];
      await window.Bokeh.embed.embed_items_notebook(docsJson, [renderItem]);
      rootModelIdRef.current = modelId;
      const doc = window.Bokeh.index.get_by_id(modelId).model.document;
      receiverRef.current = new window.Bokeh.protocol.Receiver();
      doc.on_change((event) => {
        // Bokeh tags server-applied patch events with sync=false via
        // model.setv({...}, {sync: false}) inside apply_json_patch.
        // Only forward user-initiated events (sync=true, the default).
        if (isSyncEvent(event) && event.sync) {
          eventBufferRef.current?.add(event);
        }
      });
      setRendered(docId);
    };

    embedItems();
  }, [docsJson, loaded, renderJson, rendered]);

  return (
    <div ref={ref}>
      {Object.values(renderJson.roots).map((rootId) => (
        <div key={rootId} id={rootId}>
          <div data-root-id={rootId} style={{ display: "contents" }} />
        </div>
      ))}
    </div>
  );
};

// Re-fetch the live document from the Bokeh index. DynamicMap/HoloViews
// may replace the document after initial embedding, so a stale ref would
// cause "Cannot create a patch using events from a different document".
function getDoc(id: string | null): BokehDocument | null {
  if (!id) {
    return null;
  }
  try {
    return window.Bokeh.index.get_by_id(id).model.document;
  } catch (error) {
    Logger.warn("Failed to get Bokeh document", error);
    return null;
  }
}

function isSyncEvent(x: unknown): x is { sync: boolean } {
  const isObject = !!x && typeof x === "object";
  return isObject && "sync" in x;
}

function isDocumentEvent(x: unknown): x is { document: BokehDocument } {
  const isObject = !!x && typeof x === "object";
  return isObject && "document" in x;
}

type Props = IPluginProps<T, PanelData, PluginFunctions>;
