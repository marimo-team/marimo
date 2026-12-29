/* Copyright 2026 Marimo. All rights reserved. */

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { uiElementId } from "@/__tests__/branded";
import { UI_ELEMENT_REGISTRY } from "@/core/dom/uiregistry";
import { DictPlugin } from "../DictPlugin";
import { FormPlugin, FormWrapper } from "../FormPlugin";

describe("FormPlugin", () => {
  it("keeps a newer edit and a reset through late echoes, snapshots and remounts", () => {
    const id = uiElementId("clone-0");
    const registry = UI_ELEMENT_REGISTRY;
    const wrapper = document.createElement("marimo-ui-element");
    wrapper.setAttribute("data-model-clone", "true");
    wrapper.dataset.modelId = "model";
    const host = document.createElement("div");
    wrapper.append(host);
    registry.set(id, 0);
    onTestFinished(() => {
      registry.entries.delete(id);
    });
    const input = (value: number) => {
      registry.broadcastValueUpdate(host, id, value);
      return {
        type: "marimo.clone.confirmed",
        objectId: id,
        edit: registry.pendingCloneEdit(id),
      };
    };
    const first = input(1);
    const second = input(2);
    registry.confirmCloneEdit(first, "model", 1);
    registry.registerInstance(id, host);
    registry.syncModelValue(id, 1);
    expect(registry.lookupValue(id)).toBe(2);
    const reset = input(0);
    registry.confirmCloneEdit(second, "model", 2);
    registry.syncModelValue(id, 2);
    expect(registry.lookupValue(id)).toBe(0);
    registry.confirmCloneEdit(reset, "model", 0);
    registry.syncModelValue(id, 7);
    expect(registry.lookupValue(id)).toBe(7);
    const lost = input(8);
    registry.discardCloneEdits();
    registry.syncModelValue(id, 9);
    registry.confirmCloneEdit(lost, "model", 8);
    expect(registry.lookupValue(id)).toBe(9);

    const superseded = input(10);
    registry.syncModelValue(id, 11);
    registry.confirmCloneEdit(superseded, "other", 11);
    expect(registry.lookupValue(id)).toBe(10);
    registry.confirmCloneEdit(superseded, "model", 11);
    expect(registry.lookupValue(id)).toBe(11);
    registry.syncModelValue(id, 12);
    expect(registry.lookupValue(id)).toBe(12);
  });

  it("includes a saved child value in the next submission without echoing it", () => {
    function register(name: string, value: unknown) {
      const id = uiElementId(name);
      const wrapper = document.createElement("marimo-ui-element");
      wrapper.setAttribute("object-id", id);
      const host = document.createElement("div");
      wrapper.append(host);
      document.body.append(wrapper);
      UI_ELEMENT_REGISTRY.set(id, value);
      UI_ELEMENT_REGISTRY.registerInstance(id, host);
      onTestFinished(() => {
        wrapper.remove();
        UI_ELEMENT_REGISTRY.entries.delete(id);
      });
      return { id, host };
    }
    const child = register("cell-0", 1);
    const dict = register("cell-1", { size: 1, color: "red" });
    const edit = vi.fn();
    const submit = vi.fn();
    render(
      new DictPlugin().render({
        host: dict.host,
        data: { label: null, elementIds: { [child.id]: "size" } },
        functions: {},
        value: null,
        setValue: edit,
      }),
    );
    render(
      FormPlugin.render({
        host: document.createElement("div"),
        data: FormPlugin.validator.parse({ label: null, elementId: dict.id }),
        functions: { validate: vi.fn() },
        value: null,
        setValue: submit,
      }),
    );
    act(() => UI_ELEMENT_REGISTRY.syncModelValue(child.id, 3));
    expect(edit).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Submit" }));
    expect(submit).toHaveBeenCalledWith({ size: 3, color: "red" });
  });

  it("submits the form on Ctrl+Enter and calls setValue", async () => {
    const setValue = vi.fn();
    const validate = vi.fn().mockResolvedValue(null);

    render(
      <FormWrapper
        currentValue="old-val"
        newValue="new-val"
        setValue={setValue}
        validate={validate}
        shouldValidate={false}
        clearOnSubmit={false}
        submitButtonLabel="Submit"
        bordered={true}
        loading={false}
        submitButtonDisabled={false}
        showClearButton={false}
        clearButtonLabel="Clear"
        label={null}
      >
        <input data-testid="input" />
      </FormWrapper>,
    );

    const input = screen.getByTestId("input");

    // Simulate Ctrl+Enter on input
    fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });

    await waitFor(() => {
      expect(setValue).toHaveBeenCalledWith("new-val");
    });
  });

  it("submits the form on Ctrl+Enter and runs validation when shouldValidate is true", async () => {
    const setValue = vi.fn();
    const validate = vi.fn().mockResolvedValue("Validation failed message");

    render(
      <FormWrapper
        currentValue="old-val"
        newValue="new-val"
        setValue={setValue}
        validate={validate}
        shouldValidate={true}
        clearOnSubmit={false}
        submitButtonLabel="Submit"
        bordered={true}
        loading={false}
        submitButtonDisabled={false}
        showClearButton={false}
        clearButtonLabel="Clear"
        label={null}
      >
        <input data-testid="input" />
      </FormWrapper>,
    );

    const input = screen.getByTestId("input");

    // Simulate Ctrl+Enter on input
    fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });

    await waitFor(() => {
      expect(validate).toHaveBeenCalledWith({ value: "new-val" });
      // should not submit (setValue not called) due to validation failure
      expect(setValue).not.toHaveBeenCalled();
      // error message displayed
      expect(screen.getByText("Validation failed message")).toBeInTheDocument();
    });
  });

  it("clears inputs on submission when clearOnSubmit is true", async () => {
    const setValue = vi.fn();
    const validate = vi.fn().mockResolvedValue(null);

    let mockUIElement: (HTMLElement & { reset?: () => void }) | null = null;
    const mockReset = vi.fn();

    render(
      <FormWrapper
        currentValue="old-val"
        newValue="new-val"
        setValue={setValue}
        validate={validate}
        shouldValidate={false}
        clearOnSubmit={true}
        submitButtonLabel="Submit"
        bordered={true}
        loading={false}
        submitButtonDisabled={false}
        showClearButton={false}
        clearButtonLabel="Clear"
        label={null}
      >
        <div
          ref={(el) => {
            if (el && !mockUIElement) {
              mockUIElement = document.createElement("marimo-ui-element");
              mockUIElement.setAttribute("data-testid", "mock-ui-element");
              mockUIElement.reset = mockReset;
              const inputEl = document.createElement("input");
              inputEl.type = "text";
              mockUIElement.appendChild(inputEl);
              el.appendChild(mockUIElement);
            }
          }}
        />
      </FormWrapper>,
    );

    const input = screen.getByRole("textbox");

    // Simulate Ctrl+Enter on input
    fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });

    await waitFor(() => {
      expect(setValue).toHaveBeenCalledWith("new-val");
      expect(mockReset).toHaveBeenCalled();
    });
  });

  it("does not submit on Shift+Enter", async () => {
    const setValue = vi.fn();
    const validate = vi.fn().mockResolvedValue(null);

    render(
      <FormWrapper
        currentValue="old-val"
        newValue="new-val"
        setValue={setValue}
        validate={validate}
        shouldValidate={false}
        clearOnSubmit={false}
        submitButtonLabel="Submit"
        bordered={true}
        loading={false}
        submitButtonDisabled={false}
        showClearButton={false}
        clearButtonLabel="Clear"
        label={null}
      >
        <input data-testid="input" />
      </FormWrapper>,
    );

    const input = screen.getByTestId("input");

    // Simulate Shift+Enter on input
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });

    expect(setValue).not.toHaveBeenCalled();
    expect(validate).not.toHaveBeenCalled();
  });
});
