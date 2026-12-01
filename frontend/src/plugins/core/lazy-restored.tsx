/* Copyright 2026 Marimo. All rights reserved. */
import { type DOMNode, Element as ParsedElement } from "html-react-parser";
import { atom, useAtomValue } from "jotai";
import { type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { cellShowsRestoredOutputAtom } from "@/core/executions";
import { useOutputCell } from "./output-cell";

/** A restored element within this many px of the viewport mounts. */
const MARGIN_PX = 1200;
/** Elements mounted per idle callback once the page is quiet. */
const IDLE_BATCH = 6;
/** The page counts as quiet after this long with only idle callbacks. */
const QUIET_MS = 500;
/** Mount the rest at the latest this long after the first deferral. */
const MAX_WAIT_MS = 5000;

/** Elements that are cheap, static display, and are never deferred. */
const NEVER_DEFERRED = new Set(["marimo-tex"]);

/** Space a placeholder reserves, by the element it stands for. */
const PLACEHOLDER_HEIGHT: Record<string, number> = {
  "marimo-table": 400,
  "marimo-vega": 330,
  chart: 330,
  "marimo-tabs": 120,
  "marimo-accordion": 40,
};
const DEFAULT_PLACEHOLDER_HEIGHT = 32;

const pending = new Map<Element, () => void>();
let observer: IntersectionObserver | null = null;
let draining = false;

function requestIdle(callback: (deadline?: IdleDeadline) => void): void {
  if (typeof requestIdleCallback === "function") {
    requestIdleCallback(callback);
  } else {
    setTimeout(callback, 1);
  }
}

function getObserver(): IntersectionObserver {
  observer ??= new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          mount(entry.target);
        }
      }
    },
    { rootMargin: `${MARGIN_PX}px 0px` },
  );
  return observer;
}

function mount(element: Element): void {
  const onMount = pending.get(element);
  if (!onMount) {
    return;
  }
  pending.delete(element);
  observer?.unobserve(element);
  onMount();
}

function drainBatch(): void {
  let mounted = 0;
  for (const element of pending.keys()) {
    if (mounted >= IDLE_BATCH) {
      break;
    }
    mount(element);
    mounted++;
  }
  if (pending.size > 0) {
    requestIdle(drainBatch);
  } else {
    draining = false;
  }
}

/**
 * Starts mounting deferred elements in idle time once the page is quiet:
 * idle callbacks arrive back to back with full idle periods for QUIET_MS.
 */
function scheduleDrain(): void {
  if (draining) {
    return;
  }
  draining = true;
  const start = performance.now();
  let last = start;
  let quietSince = start;
  const tick = (deadline?: IdleDeadline) => {
    const now = performance.now();
    if (now - last > 100 || (deadline && deadline.timeRemaining() < 30)) {
      quietSince = now;
    }
    last = now;
    if (now - quietSince >= QUIET_MS || now - start >= MAX_WAIT_MS) {
      drainBatch();
    } else {
      requestIdle(tick);
    }
  };
  requestIdle(tick);
}

function defer(element: Element, onMount: () => void): () => void {
  pending.set(element, onMount);
  getObserver().observe(element);
  scheduleDrain();
  return () => {
    pending.delete(element);
    observer?.unobserve(element);
  };
}

/** Whether `element` is near the viewport, or has no layout to judge by. */
function nearViewport(element: Element): boolean {
  const rect = element.getBoundingClientRect();
  if (rect.width === 0 && rect.height === 0) {
    return true;
  }
  return (
    rect.bottom >= -MARGIN_PX && rect.top <= window.innerHeight + MARGIN_PX
  );
}

/**
 * The kind of element `node` is, when it is the outermost marimo element of
 * an output and its mount may be deferred; null otherwise.
 */
export function deferredKind(node: DOMNode): string | null {
  if (
    !(node instanceof ParsedElement) ||
    !node.name.startsWith("marimo-") ||
    NEVER_DEFERRED.has(node.name)
  ) {
    return null;
  }
  for (let p = node.parent; p; p = p.parent) {
    if (p instanceof ParsedElement && p.name.startsWith("marimo-")) {
      return null;
    }
  }
  if (node.name === "marimo-ui-element") {
    const inner = node.children.find(
      (c): c is ParsedElement => c instanceof ParsedElement,
    );
    return inner?.name ?? node.name;
  }
  return node.name;
}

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

export const visibleForTesting = {
  reset() {
    pending.clear();
    observer = null;
    draining = false;
  },
};
