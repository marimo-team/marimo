/* Copyright 2026 Marimo. All rights reserved. */

import { Provider, atom, createStore } from "jotai";
import type { ModelOutput } from "@marimo-team/client/protocol";
import { createModelDrafts } from "@/core/notebook/replica/model-drafts";
import { MockExecutions } from "@/__mocks__/executions";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { act, fireEvent, render } from "@testing-library/react";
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
import { PluginSlot } from "../../core/registerReactComponent";
import { MarimoValueInputEvent } from "@/core/dom/events";
import { SetupMocks } from "@/__mocks__/common";
import { initialModeAtom } from "@/core/mode";
import { store } from "@/core/state/jotai";
import type { IPluginProps, Setter } from "../../types";
import { SliderPlugin } from "../SliderPlugin";

vi.mock("@/components/ui/slider", () => ({
  Slider: ({
    disabled,
    onValueChange,
    onValueCommit,
    onPointerDownCapture,
    value,
  }: {
    onPointerDownCapture?: () => void;
    disabled?: boolean;
    onValueChange?: (value: number[]) => void;
    onValueCommit?: (value: number[]) => void;
    value: number[];
  }) => (
    <div onPointerDownCapture={onPointerDownCapture}>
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

  // When `steps` are provided, the slider works in *index* space: `value`,
  // `start`, `stop` and `step` are all indices into the `steps` array, while
  // the editable input shows/accepts the actual step values.
  const createStepsProps = ({
    steps,
    valueIndex,
    setValue,
  }: {
    steps: number[];
    valueIndex: number;
    setValue: Mock<Setter<number>>;
  }): IPluginProps<
    number,
    z.infer<typeof SliderPlugin.prototype.validator>
  > => {
    return {
      host: document.createElement("div"),
      value: valueIndex,
      setValue,
      data: {
        initialValue: valueIndex,
        start: 0,
        stop: steps.length - 1,
        step: 1,
        label: "Test Slider",
        debounce: false,
        orientation: "horizontal" as const,
        showValue: false,
        fullWidth: false,
        includeInput: true,
        steps,
      },
      functions: {},
    };
  };

  it.each([false, true])(
    "shares the model preview and submits edits (debounce=%s)",
    (debounce) => {
      const viewStore = createStore();
      const frame = MockExecutions.seed(viewStore, []);
      const writes = createModelDrafts(viewStore, () => ({
        updateModel: async () => ({
          ok: true,
          status: 202,
          data: { id: "m1", request_id: "test" },
        }),
      }));
      const writeModelValue = vi.fn(writes.write);

      viewStore.set(frame.notebookAtom, {
        ...MockExecutions.notebook(),
        operations: ["model.update"],
      });
      const model = (value: number): ModelOutput => ({
        id: "m1",
        contract: "marimo.ui.slider.v1",
        config: {},
        state: { value },
      });
      const records = atom(new Map([["m1", model(3)]]));
      viewStore.set(activeNotebookFrameAtom, {
        ...frame,
        flush: () => undefined,
        modelsAtom: records,
        modelDraftsAtom: writes.drafts,
      });
      viewStore.set(activeNotebookReplicaAtom, {
        ...frame,
        modelsAtom: records,
        modelDraftsAtom: writes.drafts,
        writeModelValue,
        previewModelValue: writes.preview,
      });
      const props = createProps({
        debounce,
        includeInput: true,
        setValue: vi.fn(),
      });
      const wrapper = document.createElement("marimo-ui-element");
      wrapper.setAttribute("data-host-model", "");
      wrapper.setAttribute("object-id", "m1");
      wrapper.append(props.host);
      const inputEvent = vi.fn();
      props.host.addEventListener(MarimoValueInputEvent.TYPE, inputEvent);
      for (const [key, value] of Object.entries(props.data)) {
        props.host.dataset[key] = JSON.stringify(value);
      }
      const plugin = new SliderPlugin();
      const mount = () =>
        render(
          <Provider store={viewStore}>
            <PluginSlot
              plugin={plugin}
              hostElement={props.host}
              getInitialValue={() => props.value}
            />
          </Provider>,
        );
      const first = mount();
      const input = () => first.container.querySelector("input")!;
      expect(input().value).toBe("3");
      act(() => viewStore.set(records, new Map([["m1", model(7)]])));
      expect(input().value).toBe("7");
      const second = mount();
      expect(second.container.querySelector("input")!.value).toBe("7");
      expect(writeModelValue).not.toHaveBeenCalled();
      fireEvent.pointerDown(
        first.container.querySelector('button[aria-label="Slider change"]')!,
      );
      fireEvent.click(
        first.container.querySelector('button[aria-label="Slider change"]')!,
      );
      expect(writeModelValue).toHaveBeenCalledTimes(debounce ? 0 : 1);
      act(() => viewStore.set(records, new Map([["m1", model(7)]])));
      expect(second.container.querySelector("input")!.value).toBe("8");
      if (debounce) {
        fireEvent.click(
          first.container.querySelector('button[aria-label="Slider commit"]')!,
        );
      }
      expect(writeModelValue).toHaveBeenCalledExactlyOnceWith("m1", 8);
      expect(input().value).toBe("8");
      expect(second.container.querySelector("input")!.value).toBe("8");
      act(() =>
        writes.settle("m1", viewStore.get(writes.drafts).get("m1")!.key),
      );
      expect(input().value).toBe("7");
      act(() => viewStore.set(records, new Map()));
      expect(input().value).toBe("7");
      expect(input().disabled).toBe(true);
      expect(inputEvent).not.toHaveBeenCalled();
    },
  );

  const typeAndCommit = (input: HTMLElement, value: string) => {
    act(() => {
      fireEvent.change(input, { target: { value } });
      fireEvent.blur(input);
    });
  };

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
    fireEvent.pointerDown(changeButton);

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

    fireEvent.pointerDown(getByRole("button", { name: "Slider change" }));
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
      for (const [key, value] of Object.entries(props.data)) {
        props.host.dataset[key] = JSON.stringify(value);
      }
      props.host.addEventListener(MarimoValueInputEvent.TYPE, (event) => {
        setValue(event.detail.value);
      });
      const { getByRole } = render(
        <PluginSlot
          plugin={plugin}
          hostElement={props.host}
          getInitialValue={() => props.value}
        />,
      );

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
