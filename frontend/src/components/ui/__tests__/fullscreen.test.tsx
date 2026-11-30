/* Copyright 2026 Marimo. All rights reserved. */
import { act, render, renderHook } from "@testing-library/react";
import { StrictMode, useRef } from "react";
import { createPortal } from "react-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  useFullScreenClass,
  useFullScreenElement,
  useIsFullScreen,
  withFullScreenAsRoot,
  withSmartCollisionBoundary,
} from "../fullscreen";

describe("full screen element inside a shadow root", () => {
  let host: HTMLElement;
  let target: HTMLElement;

  beforeEach(() => {
    host = document.createElement("div");
    host.append(document.createElement("div"));
    const shadowRoot = host.attachShadow({ mode: "open" });
    target = document.createElement("div");
    shadowRoot.append(target);
    document.body.append(host);

    // The browser retargets document.fullscreenElement to the shadow host and
    // reports the element itself on the shadow root.
    Object.defineProperty(document, "fullscreenElement", {
      configurable: true,
      get: () => host,
    });
    Object.defineProperty(shadowRoot, "fullscreenElement", {
      configurable: true,
      get: () => target,
    });
  });

  afterEach(() => {
    Reflect.deleteProperty(document, "fullscreenElement");
    host.remove();
  });

  it("resolves the element that is actually full screen", () => {
    const { result } = renderHook(useFullScreenElement);
    expect(result.current).toBe(target);
  });

  it("portals into that element, not the host's light DOM", () => {
    const Portal = withFullScreenAsRoot(
      ({ container }: { container?: Element | DocumentFragment | null }) =>
        createPortal(
          <span data-testid="portalled" />,
          container ?? document.body,
        ),
    );
    render(<Portal />);

    expect(host.children).toHaveLength(1);
    expect(target.querySelector('[data-testid="portalled"]')).not.toBeNull();
  });
});

describe("useFullScreenClass", () => {
  let fullscreenElement: Element | null = null;

  beforeEach(() => {
    fullscreenElement = null;
    Object.defineProperty(document, "fullscreenElement", {
      configurable: true,
      get: () => fullscreenElement,
    });
  });

  afterEach(() => {
    Reflect.deleteProperty(document, "fullscreenElement");
    document.documentElement.classList.remove("marimo-fullscreen");
  });

  it("reflects fullscreen state at mount and on entry and exit", () => {
    fullscreenElement = document.body;
    const { unmount } = renderHook(useFullScreenClass);
    expect(document.documentElement).toHaveClass("marimo-fullscreen");

    fullscreenElement = null;
    act(() => document.dispatchEvent(new Event("fullscreenchange")));
    expect(document.documentElement).not.toHaveClass("marimo-fullscreen");

    fullscreenElement = document.body;
    act(() => document.dispatchEvent(new Event("fullscreenchange")));
    expect(document.documentElement).toHaveClass("marimo-fullscreen");
    unmount();
  });

  it("removes the class and listener on unmount", () => {
    fullscreenElement = document.body;
    const { unmount } = renderHook(useFullScreenClass);
    unmount();
    expect(document.documentElement).not.toHaveClass("marimo-fullscreen");

    act(() => document.dispatchEvent(new Event("fullscreenchange")));
    expect(document.documentElement).not.toHaveClass("marimo-fullscreen");
  });
});

const FullScreenFlag = ({ label }: { label: string }) => {
  const ref = useRef<HTMLDivElement>(null);
  const isFullScreen = useIsFullScreen(ref);
  useFullScreenElement();

  return (
    <div ref={ref} data-testid={label}>
      {String(isFullScreen)}
    </div>
  );
};

describe("useIsFullScreen", () => {
  let fullscreenElement: Element | null = null;

  beforeEach(() => {
    fullscreenElement = null;
    Object.defineProperty(document, "fullscreenElement", {
      configurable: true,
      get: () => fullscreenElement,
    });
  });

  afterEach(() => {
    Reflect.deleteProperty(document, "fullscreenElement");
  });

  const countFullScreenListeners = (calls: unknown[][]) =>
    calls.filter((call) => call[0] === "fullscreenchange").length;

  it("balances shared listeners across StrictMode remounts", () => {
    const add = vi.spyOn(document, "addEventListener");
    const remove = vi.spyOn(document, "removeEventListener");
    const mounted = render(
      <StrictMode>
        <FullScreenFlag label="strict" />
      </StrictMode>,
    );
    expect(
      countFullScreenListeners(add.mock.calls) -
        countFullScreenListeners(remove.mock.calls),
    ).toBe(1);
    mounted.unmount();
    expect(
      countFullScreenListeners(add.mock.calls) -
        countFullScreenListeners(remove.mock.calls),
    ).toBe(0);
    add.mockRestore();
    remove.mockRestore();
  });

  it("adds one document listener for many subscribers", () => {
    const addEventListener = vi.spyOn(document, "addEventListener");

    render(
      <>
        <FullScreenFlag label="first" />
        <FullScreenFlag label="second" />
        <FullScreenFlag label="third" />
      </>,
    );

    expect(countFullScreenListeners(addEventListener.mock.calls)).toBe(1);
    addEventListener.mockRestore();
  });

  it("removes the listener when the last subscriber unmounts", () => {
    const removeEventListener = vi.spyOn(document, "removeEventListener");

    const { unmount } = render(
      <>
        <FullScreenFlag label="first" />
        <FullScreenFlag label="second" />
      </>,
    );

    expect(countFullScreenListeners(removeEventListener.mock.calls)).toBe(0);

    unmount();

    expect(countFullScreenListeners(removeEventListener.mock.calls)).toBe(1);
    removeEventListener.mockRestore();
  });

  it("reports true for the full screen element only", () => {
    const { getByTestId } = render(
      <>
        <FullScreenFlag label="first" />
        <FullScreenFlag label="second" />
      </>,
    );

    expect(getByTestId("first")).toHaveTextContent("false");
    expect(getByTestId("second")).toHaveTextContent("false");

    fullscreenElement = getByTestId("second");
    act(() => {
      document.dispatchEvent(new Event("fullscreenchange"));
    });

    expect(getByTestId("first")).toHaveTextContent("false");
    expect(getByTestId("second")).toHaveTextContent("true");
  });
});

describe("portal wrapper environment detection", () => {
  afterEach(() => {
    document.body.removeAttribute("data-vscode-theme-kind");
    vi.restoreAllMocks();
  });

  it.each([false, true])(
    "avoids document scans on repeated renders (VS Code: %s)",
    (vscode) => {
      if (vscode) {
        document.body.setAttribute("data-vscode-theme-kind", "vscode-dark");
      }
      const Portal = withFullScreenAsRoot(
        ({
          container: _container,
        }: {
          container?: Element | DocumentFragment | null;
        }) => null,
      );
      const Boundary = withSmartCollisionBoundary(
        ({
          collisionBoundary: _boundary,
        }: {
          collisionBoundary?: Element | null;
        }) => null,
      );
      const query = vi.spyOn(document, "querySelector");
      const queryAll = vi.spyOn(document, "querySelectorAll");
      const { rerender } = render(
        <>
          <Portal />
          <Boundary />
        </>,
      );
      for (let i = 0; i < 5; i++) {
        rerender(
          <>
            <Portal />
            <Boundary />
          </>,
        );
      }
      expect(query).not.toHaveBeenCalled();
      expect(queryAll).not.toHaveBeenCalled();
    },
  );
});

describe("VS Code output container lookup", () => {
  afterEach(() => {
    document.body.removeAttribute("data-vscode-theme-kind");
    vi.restoreAllMocks();
  });

  it("shares nearest-container behavior across HOCs and resolves again after remount", () => {
    document.body.setAttribute("data-vscode-theme-kind", "vscode-dark");
    const portalContainer = vi.fn();
    const collisionBoundary = vi.fn();
    const Portal = withFullScreenAsRoot(
      ({ container }: { container?: Element | DocumentFragment | null }) => {
        portalContainer(container);
        return null;
      },
    );
    const Boundary = withSmartCollisionBoundary(
      ({
        collisionBoundary: boundary,
      }: {
        collisionBoundary?: Element | null;
      }) => {
        collisionBoundary(boundary);
        return null;
      },
    );
    const outer = document.createElement("div");
    outer.setAttribute("data-vscode-output-container", "");
    document.body.append(outer);
    try {
      for (let i = 0; i < 2; i++) {
        const inner = document.createElement("div");
        inner.setAttribute("data-vscode-output-container", "");
        const root = document.createElement("div");
        inner.attachShadow({ mode: "open" }).append(root);
        outer.append(inner);
        const closest = vi.spyOn(Element.prototype, "closest");
        const tree = () => (
          <>
            <Portal />
            <Boundary />
          </>
        );
        const { rerender, unmount } = render(tree(), { container: root });
        expect(portalContainer).toHaveBeenLastCalledWith(inner);
        expect(collisionBoundary).toHaveBeenLastCalledWith(inner);
        closest.mockClear();
        rerender(tree());
        expect(closest).not.toHaveBeenCalled();
        unmount();
        closest.mockRestore();
        inner.remove();
      }
    } finally {
      outer.remove();
    }
  });
});
