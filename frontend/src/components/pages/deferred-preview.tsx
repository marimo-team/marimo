/* Copyright 2026 Marimo. All rights reserved. */

import type { CellId, Media } from "@marimo-team/client/protocol";
import { useAtomValue, useStore } from "jotai";
import { useEffect, useMemo, useRef, useState } from "react";
import { hotkeysAtom } from "@/core/config/config";
import { parseShortcut } from "@/core/hotkeys/shortcuts";
import { serverTokenAtom } from "@/core/meta/state";
import { runtimeManagerAtom, runtimeConfigAtom } from "@/core/runtime/config";
import { ConnectionState } from "@/core/session/types";
import {
  admitPreview,
  deferredPreviewAtom,
  firstRunAtom,
  type DeferredPreview,
} from "@/core/session/deferred-preview";
import { prettyError } from "@/utils/errors";
import { RunButton } from "../editor/cell/RunButton";

function SavedOutput({ media }: { media: Media }) {
  switch (media.mimetype) {
    case "text/plain":
      return <pre className="overflow-auto p-4">{media.data}</pre>;
    case "text/html":
      // Saved HTML must not be able to request admission or reach the host.
      return (
        <iframe
          title="Saved output"
          className="w-full border-0"
          sandbox=""
          srcDoc={`<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">${media.data}`}
        />
      );
    case "image/png":
    case "image/jpeg":
      return (
        <img
          alt="Saved output"
          src={`data:${media.mimetype};base64,${media.data}`}
        />
      );
    default:
      return (
        <p className="p-4 text-muted-foreground">
          Open the editor to view this output.
        </p>
      );
  }
}

export default function PreviewPage({ preview }: { preview: DeferredPreview }) {
  const store = useStore();
  const hotkeys = useAtomValue(hotkeysAtom);
  const isRun = parseShortcut(hotkeys.getHotkey("cell.run").key);
  const outputs = useMemo(() => {
    const saved = new Map<CellId, Media>();
    for (const { execution, output } of preview.snapshot.results) {
      if (execution.cell_id && output?.media) {
        saved.set(execution.cell_id, output.media);
      }
    }
    return saved;
  }, [preview.snapshot]);
  const admission = useRef<AbortController | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string>();
  useEffect(() => () => admission.current?.abort(), []);

  async function run(id: CellId) {
    if (admission.current) {
      return;
    }
    const controller = new AbortController();
    admission.current = controller;
    setError(undefined);
    setStarting(true);
    try {
      const runtime = await admitPreview(preview, id, controller.signal);
      controller.signal.throwIfAborted();
      store.set(runtimeConfigAtom, runtime);
      await store.get(runtimeManagerAtom).initDeferred(controller.signal);
      controller.signal.throwIfAborted();
      store.set(serverTokenAtom, runtime.serverToken ?? "");
      store.set(firstRunAtom, { snapshot: preview.snapshot, id });
      store.set(deferredPreviewAtom, null);
    } catch (err) {
      if (!controller.signal.aborted) {
        admission.current = null;
        setStarting(false);
        setError(prettyError(err));
      }
    }
  }

  return (
    <main className="h-full overflow-auto p-6">
      {starting && <output>Starting editor…</output>}
      {error && <div role="alert">{error}</div>}
      {preview.snapshot.cells.map((cell) => {
        const output = outputs.get(cell.id);
        const runnable = cell.code != null && !cell.config.disabled;
        return (
          <section
            key={cell.id}
            className="mx-auto mb-4 max-w-3xl rounded-lg border"
            onKeyDown={(event) => {
              if (runnable && !event.repeat && isRun(event)) {
                event.preventDefault();
                void run(cell.id);
              }
            }}
          >
            {output && <SavedOutput media={output} />}
            <div className="flex items-start gap-3 bg-muted/30 p-4">
              <textarea
                aria-label={`Saved source for ${cell.name || cell.id}`}
                className="min-w-0 flex-1 resize-none bg-transparent font-mono text-sm"
                readOnly={true}
                wrap="off"
                rows={Math.min(30, cell.code?.split("\n").length ?? 1)}
                value={cell.code ?? "Source unavailable"}
              />
              {runnable && (
                <RunButton
                  edited={false}
                  status={starting ? "queued" : "idle"}
                  blocked={false}
                  needsRun={false}
                  connectionState={ConnectionState.NOT_STARTED}
                  config={cell.config}
                  onClick={() => void run(cell.id)}
                />
              )}
            </div>
          </section>
        );
      })}
    </main>
  );
}
