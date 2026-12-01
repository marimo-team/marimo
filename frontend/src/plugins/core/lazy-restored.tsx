/* Copyright 2026 Marimo. All rights reserved. */
import { atom, useAtomValue } from "jotai";
import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { cellShowsRestoredOutputAtom } from "@/core/executions";
import {
  DEFAULT_PLACEHOLDER_HEIGHT,
  defer,
  nearViewport,
  PLACEHOLDER_HEIGHT,
} from "./lazy-mount";
import { useOutputCell } from "./output-cell";

const notRestoredAtom = atom(false);

/**
 * Shows `children`, except for an output restored from the session file
 * that is far from the viewport. That shows an empty placeholder until it
 * nears the viewport or the page is idle, so opening a notebook does not
 * mount every chart, table and widget at once.
 */
export const LazyRestored = ({
  kind,
  children,
}: {
  kind: string;
  children: ReactNode;
}) => {
  const cellId = useOutputCell();
  const restored = useAtomValue(
    cellId === null ? notRestoredAtom : cellShowsRestoredOutputAtom(cellId),
  );
  const [mounted, setMounted] = useState(!restored);
  const ref = useRef<HTMLDivElement>(null);
  const deferred = restored && !mounted;

  useLayoutEffect(() => {
    const element = ref.current;
    if (!deferred || !element) {
      return;
    }
    if (nearViewport(element)) {
      setMounted(true);
      return;
    }
    return defer(element, () => setMounted(true));
  }, [deferred]);

  if (!deferred) {
    return children;
  }
  return (
    <div
      ref={ref}
      className="marimo-lazy-placeholder"
      data-kind={kind}
      style={{
        minHeight: PLACEHOLDER_HEIGHT[kind] ?? DEFAULT_PLACEHOLDER_HEIGHT,
      }}
    />
  );
};
