/* Copyright 2026 Marimo. All rights reserved. */

import { act, render } from "@testing-library/react";
import { Suspense } from "react";
import { assert, describe, expect, it, vi } from "vitest";
import { Deferred } from "@/utils/Deferred";
import { type Figure, Plot } from "../Plot";
import { PlotlyComponent } from "../PlotlyPlugin";

const plotly = vi.hoisted(() => ({
  react: vi.fn<(el: HTMLElement, data: Figure["data"]) => Promise<void>>(),
  redraw: vi.fn().mockResolvedValue(undefined),
  purge: vi.fn(),
}));
vi.mock("plotly.js/dist/plotly", () => ({ default: plotly }));

describe("Plot", () => {
  it("keeps a hidden trace when MathJax loads during a render", async () => {
    const renderDone = new Deferred<void>();
    plotly.react.mockImplementation((el) => {
      Object.assign(el, { on: vi.fn(), removeListener: vi.fn() });
      return renderDone.promise;
    });
    const figure: Figure = {
      data: [{ type: "scatter" }],
      layout: {},
      frames: null,
    };
    await act(async () => {
      render(
        <Suspense>
          <PlotlyComponent
            figure={figure}
            config={{}}
            value={undefined}
            setValue={vi.fn()}
            host={document.body}
          />
        </Suspense>,
      );
    });
    expect(plotly.react).toHaveBeenCalledTimes(1);
    const [el, data] = plotly.react.mock.calls[0];
    data[0].visible = "legendonly";
    const mathJax = [...document.scripts].find((script) =>
      script.src.includes("mathjax-full"),
    );
    assert.isDefined(mathJax);
    await act(() => {
      mathJax.dispatchEvent(new Event("load"));
    });
    expect(plotly.redraw).not.toHaveBeenCalled();

    await act(() => renderDone.resolve());
    expect(plotly.redraw).toHaveBeenCalledExactlyOnceWith(el);
    expect(plotly.react).toHaveBeenCalledTimes(1);
    expect(figure.data[0].visible).toBeUndefined();
  });

  it("renders once if MathJax is already loaded", async () => {
    plotly.react.mockResolvedValue(undefined);
    await act(() => {
      render(<Plot data={[]} layout={{}} mathJaxReady={true} />);
    });
    expect(plotly.react).toHaveBeenCalledTimes(1);
    expect(plotly.redraw).not.toHaveBeenCalled();
  });

  it("skips a pending redraw if the graph unmounts", async () => {
    const renderDone = new Deferred<void>();
    plotly.react.mockReturnValue(renderDone.promise);
    const props = { data: [], layout: {} };
    const view = render(<Plot {...props} mathJaxReady={false} />);
    view.rerender(<Plot {...props} mathJaxReady={true} />);
    view.unmount();
    await act(() => renderDone.resolve());
    expect(plotly.redraw).not.toHaveBeenCalled();
  });
});
