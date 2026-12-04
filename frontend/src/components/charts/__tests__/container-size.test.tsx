/* Copyright 2026 Marimo. All rights reserved. */

import { render, waitFor } from "@testing-library/react";
import { Suspense } from "react";
import type { View } from "vega";
import { afterEach, expect, it, vi } from "vitest";
import { LazyVegaEmbed } from "../lazy";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each([2, 8])(
  "resizes %i revealed charts with one run each",
  async (count) => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const notify: Array<() => void> = [];
    let width = 0;
    vi.spyOn(Element.prototype, "clientWidth", "get").mockImplementation(
      () => width,
    );
    vi.stubGlobal(
      "ResizeObserver",
      class implements ResizeObserver {
        private readonly callback: ResizeObserverCallback;
        public constructor(callback: ResizeObserverCallback) {
          this.callback = callback;
        }
        public observe(el: Element) {
          notify.push(() =>
            this.callback(
              [{ target: el, contentRect: { width } } as ResizeObserverEntry],
              this,
            ),
          );
        }
        public unobserve = vi.fn();
        public disconnect = vi.fn();
      },
    );

    const views: View[] = [];
    render(
      <Suspense>
        {Array.from({ length: count }, (_, i) => (
          <LazyVegaEmbed
            key={i}
            spec={{
              width: "container",
              height: 50,
              mark: "point",
              data: { values: [{}] },
            }}
            options={{ actions: false, renderer: "svg" }}
            onEmbed={({ view }) => views.push(view)}
          />
        ))}
      </Suspense>,
    );

    await waitFor(() => expect(views).toHaveLength(count));
    for (const view of views) {
      expect(view.width()).toBeLessThan(500);
    }
    const runs = views.map((view) => vi.spyOn(view, "runAsync"));
    async function setContainerWidth(nextWidth: number) {
      width = nextWidth;
      for (const resize of notify) {
        resize();
      }
      await new Promise(requestAnimationFrame);
    }

    async function expectVisible() {
      await waitFor(() => {
        for (const view of views) {
          expect(view.width()).toBeGreaterThan(500);
        }
      });
      for (const run of runs) {
        expect(run).toHaveBeenCalledTimes(1);
        run.mockClear();
      }
    }

    await setContainerWidth(600);
    await expectVisible();

    await setContainerWidth(0);
    for (const run of runs) {
      expect(run).not.toHaveBeenCalled();
    }
    window.dispatchEvent(new Event("resize"));
    await waitFor(() => {
      for (const view of views) {
        expect(view.width()).toBe(0);
      }
    });
    for (const run of runs) {
      run.mockClear();
    }
    await setContainerWidth(600);
    await expectVisible();
  },
);
