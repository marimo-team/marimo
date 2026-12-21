/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { expect, it } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockRequestClient } from "@/__mocks__/requests";
import { ModalProvider } from "@/components/modal/ImperativeModal";
import { requestClientAtom } from "@/core/network/requests";
import { document } from "@/core/notebook/document/__tests__/fixtures";
import { savedLayoutAtom } from "@/core/saving/state";
import { useRestartKernel } from "../useRestartKernel";

const RestartButton = () => (
  <button type="button" onClick={useRestartKernel()}>
    open
  </button>
);

it("warns about unsaved changes only when there are some", () => {
  const store = createStore();
  store.set(requestClientAtom, MockRequestClient.create());
  MockExecutions.seed(store, [], null, document());
  render(
    <Provider store={store}>
      <ModalProvider>
        <RestartButton />
      </ModalProvider>
    </Provider>,
  );

  fireEvent.click(screen.getByText("open"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent(
    "clear all variables",
  );
  expect(screen.getByRole("alertdialog")).not.toHaveTextContent("unsaved");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  store.set(savedLayoutAtom, "write-failed");
  fireEvent.click(screen.getByText("open"));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("unsaved changes");
});
