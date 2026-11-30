/* Copyright 2026 Marimo. All rights reserved. */

import type { Popover } from "radix-ui";

type PopoverContentProps = Popover.PopoverContentProps;

import React, {
  type RefObject,
  useLayoutEffect,
  useSyncExternalStore,
} from "react";
import { createSharedSubscription } from "@/utils/shared-resource";
import { isInVscodeExtension } from "@/core/vscode/is-in-vscode";

const VSCODE_OUTPUT_CONTAINER_SELECTOR = "[data-vscode-output-container]";

// vscode has smaller viewport so we need all the max-height we can get.
// Otherwise, we give a 30px buffer to the max-height.
export const MAX_HEIGHT_OFFSET = isInVscodeExtension() ? 0 : 30;

// An explicit class avoids document-wide :has(:fullscreen) style invalidation.
export function useFullScreenClass() {
  useLayoutEffect(() => {
    const syncFullScreenClass = () => {
      document.documentElement.classList.toggle(
        "marimo-fullscreen",
        Boolean(document.fullscreenElement),
      );
    };

    syncFullScreenClass();
    const unsubscribe = subscribeToFullScreen(syncFullScreenClass);
    return () => {
      unsubscribe();
      document.documentElement.classList.remove("marimo-fullscreen");
    };
  }, []);
}

/**
 * The element that is actually full screen.
 *
 * `document.fullscreenElement` is retargeted to the outermost shadow host, so
 * for a target inside a plugin's shadow root it reports the plugin host.
 * Portalling into the host appends to its light DOM, which is not rendered and
 * which the host observes to rebuild its children.
 */
export function getFullScreenElement(): Element | null {
  let element = document.fullscreenElement;
  while (element?.shadowRoot?.fullscreenElement) {
    element = element.shadowRoot.fullscreenElement;
  }
  return element;
}

/**
 * Get the full screen element if we are in full screen mode
 */
export function useFullScreenElement() {
  return useSyncExternalStore(subscribeToFullScreen, getFullScreenElement);
}

const subscribeToFullScreen = createSharedSubscription((notify) => {
  document.addEventListener("fullscreenchange", notify);
  return () => document.removeEventListener("fullscreenchange", notify);
});

/**
 * Whether the given element is the full screen element.
 *
 * The hook returns a boolean, so a component re-renders only when its own
 * element enters or leaves full screen.
 */
export function useIsFullScreen(ref: RefObject<Element | null>): boolean {
  return useSyncExternalStore(subscribeToFullScreen, () => {
    const fullScreenElement = document.fullscreenElement;
    return fullScreenElement !== null && fullScreenElement === ref.current;
  });
}

/** Resolve once per mount; both portal HOCs share the same shadow-DOM lookup. */
function VscodeOutputContainer({
  children,
}: {
  children: (container: Element | null) => React.ReactNode;
}) {
  const [container, setContainer] = React.useState<Element | null>(null);
  const ref = React.useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (ref.current) {
      setContainer(
        closestThroughShadowDOMs(ref.current, VSCODE_OUTPUT_CONTAINER_SELECTOR),
      );
    }
  }, []);
  return (
    <>
      <div ref={ref} className="contents invisible" />
      {children(container)}
    </>
  );
}

/**
 * HOC wrapping a Portal component to use the
 * full screen element as the container if we are in full screen mode
 */
export function withFullScreenAsRoot<
  T extends {
    container?: Element | DocumentFragment | null;
  },
>(Component: React.ComponentType<T>) {
  const Comp = (props: T) => {
    const fullScreenElement = useFullScreenElement();

    // If we are in the VSCode extension, we use the VSCode output container
    const vscodeOutputContainer = isInVscodeExtension();
    if (vscodeOutputContainer) {
      return (
        <VscodeOutputContainer>
          {(container) => <Component {...props} container={container} />}
        </VscodeOutputContainer>
      );
    }

    if (!fullScreenElement) {
      return <Component {...props} />;
    }

    return <Component {...props} container={fullScreenElement} />;
  };

  Comp.displayName = Component.displayName;
  return Comp;
}

/**
 * HOC wrapping a PortalContent component to set a better collision boundary,
 * when inside vscode.
 */
export function withSmartCollisionBoundary<
  T extends {
    collisionBoundary?: PopoverContentProps["collisionBoundary"];
  },
>(Component: React.ComponentType<T>) {
  const Comp = (props: T) => {
    // If we are in the VSCode extension, we use the VSCode output container
    const vscodeOutputContainer = isInVscodeExtension();
    if (vscodeOutputContainer) {
      return (
        <VscodeOutputContainer>
          {(container) => (
            <Component {...props} collisionBoundary={container} />
          )}
        </VscodeOutputContainer>
      );
    }

    return <Component {...props} />;
  };

  Comp.displayName = Component.displayName;
  return Comp;
}

/**
 * Find the closest element (with .closest), but through shadow DOMs.
 */
function closestThroughShadowDOMs(
  element: Element,
  selector: string,
): Element | null {
  let currentElement: Element | null = element;

  while (currentElement) {
    const cellElement = currentElement.closest(selector);
    if (cellElement) {
      return cellElement;
    }

    const root = currentElement.getRootNode();
    currentElement =
      root instanceof ShadowRoot ? root.host : currentElement.parentElement;

    if (currentElement === root) {
      break;
    }
  }

  return null;
}
