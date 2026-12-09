/* Copyright 2026 Marimo. All rights reserved. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { Provider, createStore, atom } from "jotai";
import { MockExecutions } from "@/__mocks__/executions";
import {
  activeNotebookReplicaAtom,
  activeNotebookFrameAtom,
} from "@/core/session/active-notebook";
import { PluginSlot } from "../../core/registerReactComponent";
import { describe, expect, test, vi } from "vitest";
import type { IPlugin } from "../../types";
import { TextInputPlugin } from "../TextInputPlugin";
import { TextAreaPlugin } from "../TextAreaPlugin";

function testLabelBehavior<D extends { label: string | null }>(
  plugin: IPlugin<string, D>,
) {
  for (const debounce of [false, true, 200]) {
    test(`${plugin.tagName} associates formatted label with debounce=${debounce}`, () => {
      const setValue = vi.fn();
      const props = {
        host: document.createElement("div"),
        value: "",
        setValue,
        functions: {},
        data: plugin.validator.parse({
          initialValue: "",
          placeholder: "",
          label: "<strong>Notes &amp; details</strong>",
          debounce,
        }),
      };
      const { rerender } = render(plugin.render(props));
      const control = screen.getByLabelText("Notes & details");
      expect(control).toHaveAccessibleName("Notes & details");
      const id = control.id;
      rerender(
        plugin.render({
          ...props,
          data: { ...props.data, label: "Updated notes" },
        }),
      );
      expect(screen.getByLabelText("Updated notes").id).toBe(id);
      rerender(
        plugin.render({ ...props, data: { ...props.data, label: null } }),
      );
      expect(control).toHaveAccessibleName("");
    });
    test(`${plugin.tagName} preserves commit timing with debounce=${debounce}`, () => {
      vi.useFakeTimers();
      try {
        const setValue = vi.fn();
        const props = {
          host: document.createElement("div"),
          value: "",
          setValue,
          functions: {},
          data: plugin.validator.parse({
            initialValue: "",
            placeholder: "",
            label: "Notes",
            debounce,
          }),
        };
        render(plugin.render(props));
        const control = screen.getByLabelText("Notes");
        if (debounce === false) {
          fireEvent.input(control, { target: { value: "hello" } });
        } else {
          fireEvent.change(control, { target: { value: "hello" } });
        }
        const immediateCalls = debounce === false ? 1 : 0;
        expect(setValue).toHaveBeenCalledTimes(immediateCalls);
        act(() => vi.advanceTimersByTime(199));
        expect(setValue).toHaveBeenCalledTimes(immediateCalls);
        if (debounce === true) {
          fireEvent.blur(control);
        } else if (typeof debounce === "number") {
          act(() => vi.advanceTimersByTime(1));
        }
        expect(setValue).toHaveBeenCalledWith("hello");
      } finally {
        vi.useRealTimers();
      }
    });
  }
}

for (const kind of ["text", "password", "email", "url"] as const) {
  test(`native association preserves ${kind} input attributes`, () => {
    const plugin = new TextInputPlugin();
    render(
      plugin.render({
        host: document.createElement("div"),
        value: "",
        setValue: vi.fn(),
        functions: {},
        data: plugin.validator.parse({
          initialValue: "",
          placeholder: "",
          label: "Account",
          kind,
          disabled: true,
          minLength: 2,
          maxLength: 30,
        }),
      }),
    );
    const control = screen.getByLabelText("Account");
    expect(control).toHaveAttribute("type", kind);
    expect(control).toBeDisabled();
    expect(control).toBeRequired();
    expect(control).toHaveAttribute("minlength", "2");
    expect(control).toHaveAttribute("maxlength", "30");
  });
}

describe("email validation with debounce=true", () => {
  const plugin = new TextInputPlugin();
  const props = (value: string) => ({
    host: document.createElement("div"),
    value,
    setValue: vi.fn(),
    functions: {},
    data: plugin.validator.parse({
      initialValue: "",
      placeholder: "",
      label: "Email",
      kind: "email",
      debounce: true,
    }),
  });

  test("marks an invalid email once it is committed on blur", () => {
    const { rerender } = render(plugin.render(props("")));
    const control = screen.getByLabelText("Email");
    fireEvent.change(control, { target: { value: "not-an-email" } });
    fireEvent.blur(control);
    rerender(plugin.render(props("not-an-email")));
    expect(control).toHaveClass("border-destructive");
  });

  test("marks an invalid email once it is committed with Enter", () => {
    const first = props("");
    const { rerender } = render(plugin.render(first));
    const control = screen.getByLabelText("Email");
    fireEvent.change(control, { target: { value: "not-an-email" } });
    fireEvent.keyDown(control, { key: "Enter" });
    expect(first.setValue).toHaveBeenCalledWith("not-an-email");
    rerender(plugin.render(props("not-an-email")));
    expect(control).toHaveClass("border-destructive");
  });

  test("clears the error once the email is corrected", () => {
    const { rerender } = render(plugin.render(props("not-an-email")));
    const control = screen.getByLabelText("Email");
    expect(control).toHaveClass("border-destructive");
    rerender(plugin.render(props("me@example.com")));
    expect(control).not.toHaveClass("border-destructive");
  });
});

function testMultipleInstances<D>(plugin: IPlugin<string, D>) {
  test(`${plugin.tagName} keeps repeated labels independently associated`, () => {
    const props = {
      host: document.createElement("div"),
      value: "",
      setValue: vi.fn(),
      functions: {},
      data: plugin.validator.parse({
        initialValue: "",
        placeholder: "",
        label: "Notes",
      }),
    };
    render(
      <>
        {plugin.render(props)}
        {plugin.render(props)}
      </>,
    );
    const controls = screen.getAllByLabelText("Notes");
    expect(controls).toHaveLength(2);
    expect(controls[0].id).not.toBe(controls[1].id);
    expect(controls[0]).toHaveAccessibleName("Notes");
    expect(controls[1]).toHaveAccessibleName("Notes");
  });
}

testLabelBehavior(new TextInputPlugin());
testLabelBehavior(new TextAreaPlugin());
testMultipleInstances(new TextInputPlugin());
testMultipleInstances(new TextAreaPlugin());

test("a password field writes the entered value and displays host confirmations", () => {
  const store = createStore();
  const frame = MockExecutions.seed(store, []);
  const plugin = new TextInputPlugin();
  const model = (value: string) => ({
    id: "password",
    contract: plugin.model.contract,
    config: { kind: "password" },
    state: { value },
  });
  const records = atom(new Map([["password", model("demo-initial")]]));
  store.set(frame.notebookAtom, {
    ...MockExecutions.notebook(),
    operations: ["model.update"],
  });
  store.set(activeNotebookFrameAtom, {
    ...frame,
    modelsAtom: records,
    flush: () => undefined,
  });
  const writeModelValue = vi.fn();
  store.set(activeNotebookReplicaAtom, {
    ...frame,
    modelsAtom: records,
    writeModelValue,
  });
  const mount = () => {
    const wrapper = document.createElement("marimo-ui-element");
    wrapper.setAttribute("data-host-model", "");
    wrapper.setAttribute("object-id", "password");
    const host = document.createElement("div");
    wrapper.append(host);
    for (const [key, value] of Object.entries({
      kind: "password",
      initialValue: "",
      placeholder: "",
      label: "Password",
      passwordHasValue: true,
      debounce: true,
    })) {
      host.dataset[key] = JSON.stringify(value);
    }
    const view = render(
      <Provider store={store}>
        <PluginSlot
          hostElement={host}
          plugin={plugin}
          getInitialValue={() => ""}
        />
      </Provider>,
    );
    return view.container.querySelector("input")!;
  };
  const first = mount(),
    peer = mount();
  expect(first).toHaveAttribute("type", "password");
  expect(first).toHaveValue("demo-initial");
  fireEvent.change(first, { target: { value: "demo-edit" } });
  expect(writeModelValue).not.toHaveBeenCalled();
  fireEvent.keyDown(first, { key: "Enter" });
  expect(writeModelValue).toHaveBeenCalledExactlyOnceWith(
    "password",
    "demo-edit",
  );
  act(() => store.set(records, new Map([["password", model("demo-edit")]])));
  expect(peer).toHaveValue("demo-edit");
  act(() => store.set(records, new Map()));
  expect(first).toBeDisabled();
});
