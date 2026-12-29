/* Copyright 2026 Marimo. All rights reserved. */

import type { Model } from "@marimo-team/client/protocol";
import { Slider } from "@marimo-team/client/widgets/slider";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { Provider } from "jotai";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type Mock,
  vi,
} from "vitest";
import type { z } from "zod";
import { SetupMocks } from "@/__mocks__/common";
import { acceptedWrite, mockModel } from "@/__mocks__/model";
import { initialModeAtom } from "@/core/mode";
import { store } from "@/core/state/jotai";
import type { IPluginProps, Setter } from "../../types";
import { SliderPlugin } from "../SliderPlugin";

vi.mock("@/components/ui/slider", () => ({
  Slider: ({
    disabled,
    onValueChange,
    onValueCommit,
    value,
  }: {
    disabled?: boolean;
    onValueChange?: (value: number[]) => void;
    onValueCommit?: (value: number[]) => void;
    value: number[];
  }) => (
    <div>
      <button
        aria-label="Slider change"
        disabled={disabled}
        onClick={() => onValueChange?.([value[0] + 1])}
        type="button"
      />
      <button
        aria-label="Slider commit"
        disabled={disabled}
        onClick={() => onValueCommit?.(value)}
        type="button"
      />
    </div>
  ),
}));

SetupMocks.resizeObserver();

describe("SliderPlugin", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    store.set(initialModeAtom, "edit");
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const createProps = ({
    debounce,
    includeInput,
    setValue,
  }: {
    debounce: boolean;
    includeInput: boolean;
    setValue: Mock<Setter<number>>;
  }): IPluginProps<
    number,
    z.infer<typeof SliderPlugin.prototype.validator>
  > => {
    return {
      host: document.createElement("div"),
      value: 5,
      setValue,
      data: {
        initialValue: 5,
        start: 0,
        stop: 10,
        step: 1,
        label: "Test Slider",
        debounce,
        orientation: "horizontal" as const,
        showValue: false,
        fullWidth: false,
        includeInput,
        steps: null,
      },
      functions: {},
    };
  };

  // The wire value is an index. The input displays the corresponding step.
  const createStepsProps = ({
    steps,
    valueIndex,
    setValue,
  }: {
    steps: number[];
    valueIndex: number;
    setValue: Mock<Setter<number>>;
  }) => {
    const props = createProps({
      debounce: false,
      includeInput: true,
      setValue,
    });
    return {
      ...props,
      value: valueIndex,
      data: {
        ...props.data,
        initialValue: valueIndex,
        stop: steps.length - 1,
        steps,
      },
    };
  };

  const typeAndCommit = (input: HTMLElement, value: string) => {
    act(() => {
      fireEvent.change(input, { target: { value } });
      fireEvent.blur(input);
    });
  };

  function modelViews(overrides: Partial<Model> = {}, parentValue?: number) {
    const model = mockModel({
      id: "m",
      contract: Slider.id,
      config: {
        start: 0,
        stop: 3,
        steps: [1, 3, 6, 10],
        step: 1,
        label: null,
        "show-value": true,
      },
      state: { value: 0 },
      ...overrides,
    });
    const connected = (ready: boolean) => act(() => model.connected(ready));
    const publish = (value: number) => act(() => model.publish({ value }));
    const plugin = new SliderPlugin();
    const setValue = vi.fn();
    const view = () => {
      const props = createProps({
        debounce: false,
        includeInput: false,
        setValue,
      });
      const wrapper = document.createElement("marimo-ui-element");
      wrapper.dataset.modelId = model.id;
      if (parentValue !== undefined) {
        wrapper.dataset.modelClone = "true";
        wrapper.setAttribute("object-id", "slider-1");
        props.value = parentValue;
      }
      wrapper.append(props.host);
      return plugin.render(props);
    };
    const { getAllByRole, getAllByText } = render(
      <Provider store={model.store}>
        <div>{view()}</div>
        <div>{view()}</div>
      </Provider>,
    );
    const buttons = () => getAllByRole("button", { name: "Slider change" });
    const expectBoth = (text: string) =>
      expect(getAllByText(text)).toHaveLength(2);
    const reset = () => act(model.reset);
    return {
      send: model.send,
      reply: model.reply,
      buttons,
      expectBoth,
      publish,
      publishWrite: (value: number) => act(() => model.publishWrite({ value })),
      reset,
      connected,
      setValue,
    };
  }

  it("uses the model's steps and the parent's draft for a clone", () => {
    const { buttons, setValue, send, expectBoth } = modelViews({}, 1);
    expectBoth("3");
    fireEvent.click(buttons()[0]);
    expect(setValue).toHaveBeenCalledWith(2);
    expect(send).not.toHaveBeenCalled();
  });

  it("uses the local slider in a static export with a saved model ID", () => {
    vi.stubGlobal("__MARIMO_STATIC__", { files: {} });
    const { buttons, setValue, send } = modelViews();
    fireEvent.click(buttons()[0]);
    expect(setValue).toHaveBeenCalledWith(6);
    expect(send).not.toHaveBeenCalled();
  });

  it("shows a contract mismatch in place of the slider", () => {
    const { expectBoth } = modelViews({ contract: "marimo.ui.slider.v2" });
    expectBoth(`Expected ${Slider.id}, received marimo.ui.slider.v2`);
    expect(screen.getAllByRole("alert")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Slider change" })).toBeNull();
  });

  it("identifies invalid configuration fields", () => {
    const { expectBoth } = modelViews({ config: {} });
    expectBoth("config.start");
    expect(screen.getAllByRole("alert")).toHaveLength(2);
  });

  it("replaces a state error when a valid patch arrives", () => {
    const { expectBoth, publish, buttons } = modelViews({
      state: { value: "bad" },
    });
    expectBoth("state.value");
    publish(1);
    expect(screen.queryByRole("alert")).toBeNull();
    expectBoth("3");
    expect(buttons()[0]).toBeEnabled();
  });

  it("shares step indices across views and submits only the latest queued edit", async () => {
    const {
      send,
      reply,
      buttons,
      expectBoth,
      publish,
      publishWrite,
      setValue,
    } = modelViews();
    send.mockResolvedValueOnce(acceptedWrite({ value: 3 }));
    expectBoth("1");
    fireEvent.click(buttons()[0]);
    expectBoth("3");
    fireEvent.click(buttons()[1]);
    fireEvent.click(buttons()[0]);
    expectBoth("10");
    expect(send).toHaveBeenCalledOnce();
    publishWrite(1);
    expectBoth("10");
    await act(async () => reply.resolve(acceptedWrite({ value: 1 })));
    expect(send.mock.calls.map(([call]) => call.body)).toEqual([
      { state: { value: 1 } },
      { state: { value: 3 } },
    ]);
    expectBoth("10");
    publishWrite(3);
    publish(2);
    expectBoth("6");
    expect(setValue).not.toHaveBeenCalled();
  });

  it("restores the latest confirmed value in both views on rejection", async () => {
    const { send, reply, buttons, expectBoth, publish } = modelViews();
    fireEvent.click(buttons()[1]);
    expect(send).toHaveBeenCalledOnce();
    publish(2);
    expectBoth("3");
    await act(async () =>
      reply.resolve({
        status: 400,
        body: {
          status: 400,
          title: "Invalid value",
          type: "urn:marimo:problem:invalid",
        },
      }),
    );
    expectBoth("6");
  });

  it("resumes the latest queued edit after replay and accepts a no-op without a patch", async () => {
    const {
      send,
      reply,
      buttons,
      expectBoth,
      publish,
      publishWrite,
      connected,
    } = modelViews();
    send.mockResolvedValueOnce(acceptedWrite({ value: 2 }, false));
    fireEvent.click(buttons()[0]);
    fireEvent.click(buttons()[1]);
    connected(false);
    expectBoth("6");
    expect(buttons()[0]).toBeDisabled();
    await act(async () => reply.resolve(acceptedWrite({ value: 1 })));
    publishWrite(1);
    publish(2);
    expect(send).toHaveBeenCalledOnce();
    await act(async () => {
      connected(true);
    });
    expect(send).toHaveBeenCalledTimes(2);
    expectBoth("6");
    publish(0);
    expectBoth("1");
  });

  it("discards pending and queued edits before a replacement snapshot", async () => {
    const { send, reply, buttons, expectBoth, reset, publish } = modelViews();
    fireEvent.click(buttons()[0]);
    fireEvent.click(buttons()[0]);
    reset();
    expect(buttons()[0]).toBeDisabled();
    expect(screen.queryByRole("alert")).toBeNull();
    publish(0);
    await act(async () => reply.resolve(acceptedWrite({ value: 1 })));
    expectBoth("1");
    expect(send).toHaveBeenCalledOnce();
  });

  it.each([
    { step: 1 / 30, value: 35.86666666666667, expected: "35.87" },
    { step: 0.1, value: 0.30000000000000004, expected: "0.3" },
    { step: 0.25, value: 1.25, expected: "1.25" },
    { step: 0.001, value: 1.234, expected: "1.234" },
    { step: 1e-7, value: 3e-7, expected: "3.0e-7" },
    { step: 1e-15, value: 3e-15, expected: "3.0e-15" },
    { step: 1, value: 1.0001, expected: "1.0001", start: 0.0001 },
    { step: undefined, value: 0.1234, expected: "0.1234" },
    { step: 1, value: 1, expected: "1.234", steps: [1, 1.234, 2] },
  ])(
    "formats the displayed value for step $step",
    ({ step, value, expected, start = 0, steps = null }) => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createProps({
        debounce: false,
        includeInput: false,
        setValue,
      });
      const { getByText } = render(
        plugin.render({
          ...props,
          value,
          data: {
            ...props.data,
            step,
            start,
            steps,
            stop: 60,
            showValue: true,
          },
        }),
      );

      expect(getByText(expected)).toBeVisible();
      expect(setValue).not.toHaveBeenCalled();
    },
  );

  it("slider triggers setValue immediately when debounce is false", () => {
    const plugin = new SliderPlugin();
    const setValue = vi.fn();
    const props = createProps({
      debounce: false,
      includeInput: false,
      setValue,
    });
    const { getByRole } = render(plugin.render(props));

    act(() => {
      vi.advanceTimersByTime(0);
    });

    const changeButton = getByRole("button", { name: "Slider change" });

    act(() => {
      fireEvent.click(changeButton);
    });

    expect(setValue).toHaveBeenCalledWith(6);
  });

  it("slider waits until commit before calling setValue when debounce is true", () => {
    const plugin = new SliderPlugin();
    const setValue = vi.fn();
    const props = createProps({
      debounce: true,
      includeInput: false,
      setValue,
    });
    const { getByRole } = render(plugin.render(props));

    act(() => {
      vi.advanceTimersByTime(0);
    });

    const changeButton = getByRole("button", { name: "Slider change" });
    const commitButton = getByRole("button", { name: "Slider commit" });

    act(() => {
      fireEvent.click(changeButton);
    });

    expect(setValue).not.toHaveBeenCalled();

    act(() => {
      fireEvent.click(commitButton);
    });

    expect(setValue).toHaveBeenCalledWith(6);
  });

  it("editable input triggers setValue immediately even when slider debounce is true", () => {
    const plugin = new SliderPlugin();
    const setValue = vi.fn();
    const props = createProps({ debounce: true, includeInput: true, setValue });
    const { getByRole } = render(plugin.render(props));

    act(() => {
      vi.advanceTimersByTime(0);
    });

    // The react-aria NumberField renders an input textbox.
    const numericInput = getByRole("textbox");

    act(() => {
      // Simulate typing a new value and pressing enter
      // With React-Aria NumberField, onChange fires on blur or enter
      fireEvent.change(numericInput, { target: { value: "9" } });
      fireEvent.blur(numericInput);
    });

    // Because the user explicitly typed 9 in the editable input,
    // setValue should be called immediately regardless of debounce=true.
    expect(setValue).toHaveBeenCalledWith(9);
  });

  it("preserves an uncommitted drag until the controlled value changes", () => {
    const plugin = new SliderPlugin();
    const setValue = vi.fn();
    const props = createProps({
      debounce: true,
      includeInput: false,
      setValue,
    });
    const { getByRole, rerender } = render(plugin.render(props));

    fireEvent.click(getByRole("button", { name: "Slider change" }));
    rerender(
      plugin.render({ ...props, data: { ...props.data, label: "Updated" } }),
    );
    fireEvent.click(getByRole("button", { name: "Slider commit" }));
    expect(setValue).toHaveBeenLastCalledWith(6);

    rerender(plugin.render({ ...props, value: 2 }));
    fireEvent.click(getByRole("button", { name: "Slider commit" }));
    expect(setValue).toHaveBeenLastCalledWith(2);
  });

  describe("editable input with steps (regression for #9850)", () => {
    it("displays the actual step value, not the index", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      // steps[0] === -4, displayed value must be -4 (not the index 0).
      const props = createStepsProps({
        steps: [-4, -3, -2, -1],
        valueIndex: 0,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox") as HTMLInputElement;
      expect(input.value).toBe("-4");
    });

    it("displays decimal step values without float artifacts", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createStepsProps({
        steps: [0.1, 0.2, 0.3, 0.4],
        valueIndex: 2,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox") as HTMLInputElement;
      expect(input.value).toBe("0.3");
    });

    it("steps decimal input increment and decrement buttons move between steps", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createStepsProps({
        steps: [0.1, 0.2, 0.3, 0.4],
        valueIndex: 2,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const decrement = getByRole("button", {
        name: "Decrease Test Slider value input",
      });
      const increment = getByRole("button", {
        name: "Increase Test Slider value input",
      });

      expect(decrement).not.toBeDisabled();

      act(() => {
        fireEvent.click(decrement);
      });
      expect(setValue.mock.calls).toEqual([[1]]);

      act(() => {
        fireEvent.click(increment);
      });
      expect(setValue).toHaveBeenLastCalledWith(2);
    });

    it("maps a typed integer step value back to its index", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createStepsProps({
        steps: [1, 2, 3, 4],
        valueIndex: 0,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox");
      // Typing "4" should select the last step (index 3), not index 4.
      typeAndCommit(input, "4");
      expect(setValue).toHaveBeenLastCalledWith(3);

      // Typing "2" should select index 1, not get "stuck" on 3.
      typeAndCommit(input, "2");
      expect(setValue).toHaveBeenLastCalledWith(1);
    });

    it("maps fractional step values back to their index", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createStepsProps({
        steps: [0.1, 0.2, 0.3, 0.4],
        valueIndex: 0,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox");
      typeAndCommit(input, "0.3");
      expect(setValue).toHaveBeenLastCalledWith(2);
    });

    it("maps negative step values back to their index", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createStepsProps({
        steps: [-4, -3, -2, -1],
        valueIndex: 0,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox");
      typeAndCommit(input, "-2");
      expect(setValue).toHaveBeenLastCalledWith(2);
    });

    it("clamps out-of-range typed values to the nearest step index", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      const props = createStepsProps({
        steps: [1, 2, 3, 4],
        valueIndex: 0,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox");
      // Above the max step -> clamps to the last index.
      typeAndCommit(input, "100");
      expect(setValue).toHaveBeenLastCalledWith(3);
    });

    it("does not crash when steps shrink while the index is temporarily out of range", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      // Start at the last index of a 5-element steps array.
      const props = createStepsProps({
        steps: [10, 20, 30, 40, 50],
        valueIndex: 4,
        setValue,
      });
      const { getByRole, rerender } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      // Shrink `steps` so the held index (4) is now out of range. Updating
      // the controlled index must render the new valid step without throwing.
      const shrunkProps = createStepsProps({
        steps: [10, 20],
        valueIndex: 1,
        setValue,
      });
      expect(() => {
        act(() => {
          rerender(plugin.render(shrunkProps));
          vi.advanceTimersByTime(0);
        });
      }).not.toThrow();

      const input = getByRole("textbox") as HTMLInputElement;
      expect(input.value).toBe("20");
    });

    it("nudges to the adjacent step on non-uniform steps even when the current step is nearest (known caveat)", () => {
      const plugin = new SliderPlugin();
      const setValue = vi.fn();
      // Non-uniform steps; start at index 2 (value 10).
      const props = createStepsProps({
        steps: [0, 1, 10, 100],
        valueIndex: 2,
        setValue,
      });
      const { getByRole } = render(plugin.render(props));

      act(() => {
        vi.advanceTimersByTime(0);
      });

      const input = getByRole("textbox");
      // 10 is far closer to 12 than 100 is, but because 12 > 10 the input nudges
      // up one index. This documents the stepper-vs-typing limitation: onChange
      // can't distinguish a typed value from a stepper-button increment.
      typeAndCommit(input, "12");
      expect(setValue).toHaveBeenLastCalledWith(3);
    });
  });
});
