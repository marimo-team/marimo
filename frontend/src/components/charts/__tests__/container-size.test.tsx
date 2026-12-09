/* Copyright 2026 Marimo. All rights reserved. */

import { render, waitFor } from "@testing-library/react";
import { Suspense } from "react";
import type { View } from "vega";
import { afterEach, assert, expect, it, vi } from "vitest";
import { LazyVegaEmbed } from "../lazy";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each([2, 8])(
  "resizes %i chart containers independently on reveal",
  async (count) => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const observers = new WeakMap<Element, (width: number) => void>();
    vi.stubGlobal(
      "ResizeObserver",
      class implements ResizeObserver {
        private readonly callback: ResizeObserverCallback;
        public constructor(callback: ResizeObserverCallback) {
          this.callback = callback;
        }
        public observe(target: Element) {
          observers.set(target, (width) =>
            this.callback(
              [
                {
                  target,
                  contentRect: new DOMRectReadOnly(0, 0, width, 0),
                  borderBoxSize: [],
                  contentBoxSize: [],
                  devicePixelContentBoxSize: [],
                },
              ],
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
    const [firstView, ...siblingViews] = views;
    assert(firstView);
    const firstRun = vi.spyOn(firstView, "runAsync");
    const siblingRuns = siblingViews.map((view) => vi.spyOn(view, "runAsync"));
    const runs = [firstRun, ...siblingRuns];

    async function setContainerWidths(charts: readonly View[], width: number) {
      for (const view of charts) {
        const target = view.container();
        assert(target);
        const notify = observers.get(target);
        assert(notify);
        vi.spyOn(target, "clientWidth", "get").mockReturnValue(width);
        notify(width);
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

    await setContainerWidths([firstView], 600);
    await waitFor(() => expect(firstView.width()).toBeGreaterThan(500));
    expect(firstRun).toHaveBeenCalledTimes(1);
    for (const run of siblingRuns) {
      expect(run).not.toHaveBeenCalled();
    }

    await setContainerWidths(siblingViews, 600);
    await expectVisible();

    await setContainerWidths(views, 0);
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
    await setContainerWidths(views, 600);
    await expectVisible();
  },
);
