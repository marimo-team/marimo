/* Copyright 2026 Marimo. All rights reserved. */
import { type DOMNode, Element as ParsedElement } from "html-react-parser";

// Schedules the mount of restored outputs that LazyRestored defers.

/** A restored element within this many px of the viewport mounts. */
const MARGIN_PX = 1200;
/** Elements mounted per idle callback once the page is quiet. */
const IDLE_BATCH = 6;
/** The page counts as quiet after this long with only idle callbacks. */
const QUIET_MS = 500;
/** Mount the rest at the latest this long after the first deferral. */
const MAX_WAIT_MS = 5000;
/** Each later batch mounts at the latest this long after the previous one. */
const BATCH_MAX_WAIT_MS = 1000;
/** An output counts as rendered after this long with no DOM changes. */
const SETTLE_QUIET_MS = 300;
/** Stop waiting for an output to render after this long. */
const SETTLE_MAX_WAIT_MS = 5000;

/** Elements that are cheap, static display, and are never deferred. */
const NEVER_DEFERRED = new Set(["marimo-tex"]);

/** Space a placeholder reserves, by the element it stands for. */
export const PLACEHOLDER_HEIGHT: Record<string, number> = {
  "marimo-table": 400,
  "marimo-vega": 330,
  chart: 330,
  "marimo-tabs": 120,
  "marimo-accordion": 40,
};
export const DEFAULT_PLACEHOLDER_HEIGHT = 32;

const pending = new Map<Element, () => void>();
let observer: IntersectionObserver | null = null;
let draining = false;

/** Runs `callback` in idle time, or after `timeout` ms if the page stays busy. */
function requestIdle(
  callback: (deadline?: IdleDeadline) => void,
  timeout: number,
): void {
  if (typeof requestIdleCallback === "function") {
    requestIdleCallback(callback, { timeout });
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
    requestIdle(drainBatch, BATCH_MAX_WAIT_MS);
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
      requestIdle(tick, MAX_WAIT_MS - (now - start));
    }
  };
  requestIdle(tick, MAX_WAIT_MS);
}

export function defer(element: Element, onMount: () => void): () => void {
  if (typeof IntersectionObserver === "undefined") {
    onMount();
    return () => undefined;
  }
  pending.set(element, onMount);
  getObserver().observe(element);
  scheduleDrain();
  return () => {
    pending.delete(element);
    observer?.unobserve(element);
  };
}

/**
 * Mounts the deferred elements inside `root` at once, and resolves once they
 * have rendered, so that a screenshot of `root` shows them.
 */
export async function mountDeferredElements(root: Element): Promise<void> {
  let mounted = false;
  for (const element of pending.keys()) {
    if (root.contains(element)) {
      mount(element);
      mounted = true;
    }
  }
  if (mounted) {
    // Lazy plugins can render in several asynchronous steps.
    await new Promise<void>((resolve) => {
      const finish = () => {
        mutationObserver.disconnect();
        clearTimeout(quietTimeout);
        clearTimeout(maxTimeout);
        resolve();
      };
      let quietTimeout = setTimeout(finish, SETTLE_QUIET_MS);
      const maxTimeout = setTimeout(finish, SETTLE_MAX_WAIT_MS);
      const mutationObserver = new MutationObserver(() => {
        clearTimeout(quietTimeout);
        quietTimeout = setTimeout(finish, SETTLE_QUIET_MS);
      });
      mutationObserver.observe(root, {
        subtree: true,
        childList: true,
        attributes: true,
        characterData: true,
      });
    });
  }
}

/** Whether `element` is near the viewport, or has no layout to judge by. */
export function nearViewport(element: Element): boolean {
  const rect = element.getBoundingClientRect();
  if (rect.width === 0 && rect.height === 0) {
    return true;
  }
  return (
    rect.bottom >= -MARGIN_PX && rect.top <= window.innerHeight + MARGIN_PX
  );
}

function containsSidebar(node: ParsedElement): boolean {
  return (
    node.name === "marimo-sidebar" ||
    node.children.some(
      (child) => child instanceof ParsedElement && containsSidebar(child),
    )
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
  // Sidebars change the layout and can remount their own cell.
  if (containsSidebar(node)) {
    return null;
  }
  if (node.name === "marimo-ui-element") {
    const inner = node.children.find(
      (c): c is ParsedElement => c instanceof ParsedElement,
    );
    return inner?.name ?? node.name;
  }
  return node.name;
}

export const visibleForTesting = {
  reset() {
    pending.clear();
    observer = null;
    draining = false;
  },
};
