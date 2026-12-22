/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, renderHook, screen } from "@testing-library/react";
import { atom, createStore, Provider } from "jotai";
import { expect, it } from "vitest";
import { partial } from "@/__mocks__/partial";
import { MockRequestClient } from "@/__mocks__/requests";
import { ModalProvider } from "@/components/modal/ImperativeModal";
import { requestClientAtom } from "@/core/network/requests";
import { document as documentFixture } from "@/core/notebook/document/__tests__/fixtures";
import type { NotebookReplica } from "@/core/notebook/replica";
import { activeNotebookReplicaAtom } from "@/core/session/active-notebook";
import { useRestartKernel } from "../useRestartKernel";

it("checks for unsaved changes each time the restart dialog opens", () => {
  const store = createStore();
  const saved = documentFixture();
  const shownDocumentAtom = atom(saved);
  store.set(
    activeNotebookReplicaAtom,
    partial<NotebookReplica>({ shownDocumentAtom }),
  );
  store.set(requestClientAtom, MockRequestClient.create());
  const { result } = renderHook(useRestartKernel, {
    wrapper: ({ children }) => (
      <Provider store={store}>
        <ModalProvider>{children}</ModalProvider>
      </Provider>
    ),
  });
  const restart = result.current;

  act(restart);
  const dialog = screen.getByRole("alertdialog");
  expect(dialog).toHaveTextContent("lose all data that's in memory");
  expect(dialog).not.toHaveTextContent("unsaved changes");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  store.set(shownDocumentAtom, {
    ...saved,
    revision: { ...saved.revision, etag: "edited" },
  });
  act(restart);
  const reopened = screen.getByRole("alertdialog");
  expect(reopened).toHaveTextContent("lose all data that's in memory");
  expect(reopened).toHaveTextContent("lose any unsaved changes");
});
