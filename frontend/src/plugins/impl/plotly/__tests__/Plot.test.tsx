/* Copyright 2026 Marimo. All rights reserved. */

import { act, render } from "@testing-library/react";
import { Suspense } from "react";
import { assert, describe, expect, it, vi } from "vitest";
import { Deferred } from "@/utils/Deferred";
import { type Figure, Plot } from "../Plot";
import { PlotlyComponent } from "../PlotlyPlugin";

const plotly = vi.hoisted(() => ({
  react:
    vi.fn<
      (
        el: HTMLElement,
        data: Figure["data"],
        layout: Figure["layout"],
      ) => Promise<void>
    >(),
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

  it("preserves live 3D scene cameras per scene on truthy matching uirevision and respects A->B->A and falsy opt-out (#5530)", async () => {
    const liveCamera = { eye: { x: 2.1, y: 1.4, z: 0.7 } };
    const liveCamera2 = { eye: { x: 0.4, y: 0.9, z: 2.2 } };
    plotly.react.mockImplementation((el) => {
      Object.assign(el, {
        _fullLayout: {
          scene: { dragmode: "pan", _scene: { getCamera: () => liveCamera } },
          scene2: { _scene: { getCamera: () => liveCamera2 } },
        },
      });
      return Promise.resolve();
    });

    const view = render(
      <Plot data={[]} layout={{ uirevision: 1 }} mathJaxReady={true} />,
    );
    // Same truthy uirevision preserves both scenes and keeps figure scene props.
    await act(async () => {
      view.rerender(
        <Plot
          data={[]}
          layout={{
            uirevision: 1,
            scene: { xaxis: { title: { text: "X" } } },
          }}
          mathJaxReady={true}
        />,
      );
    });
    const preserved = plotly.react.mock.calls.at(-1)?.[2];
    expect(preserved?.scene?.camera).toEqual(liveCamera);
    expect(preserved?.scene?.dragmode).toBe("pan");
    expect(preserved?.scene?.xaxis).toEqual({ title: { text: "X" } });
    expect((preserved as Record<string, unknown>).scene2).toEqual({
      camera: liveCamera2,
    });

    // Per-scene uirevision bump resets only scene2 while preserving scene.
    await act(async () => {
      view.rerender(
        <Plot
          data={[]}
          layout={
            {
              uirevision: 1,
              scene2: { uirevision: "1:2" },
            } as Figure["layout"]
          }
          mathJaxReady={true}
        />,
      );
    });
    const isolated = plotly.react.mock.calls.at(-1)?.[2];
    expect(isolated?.scene?.camera).toEqual(liveCamera);
    expect(
      (isolated as Record<string, { camera?: unknown }>).scene2?.camera,
    ).toBeUndefined();

    // A -> B -> A global uirevision transition resets on B and does not resurrect on A.
    await act(async () => {
      view.rerender(
        <Plot data={[]} layout={{ uirevision: "B" }} mathJaxReady={true} />,
      );
    });
    expect(plotly.react.mock.calls.at(-1)?.[2]?.scene).toBeUndefined();
    await act(async () => {
      view.rerender(
        <Plot data={[]} layout={{ uirevision: 1 }} mathJaxReady={true} />,
      );
    });
    expect(plotly.react.mock.calls.at(-1)?.[2]?.scene).toBeUndefined();

    // Falsy uirevision opts out even when unchanged between renders.
    await act(async () => {
      view.rerender(
        <Plot data={[]} layout={{ uirevision: false }} mathJaxReady={true} />,
      );
    });
    await act(async () => {
      view.rerender(
        <Plot data={[]} layout={{ uirevision: false }} mathJaxReady={true} />,
      );
    });
    expect(plotly.react.mock.calls.at(-1)?.[2]?.scene).toBeUndefined();
  });
});
