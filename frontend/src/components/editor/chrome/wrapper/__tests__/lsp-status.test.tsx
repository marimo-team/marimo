/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { connectionAtom } from "@/core/network/connection";
import { API } from "@/core/network/api";
import { ConnectionState } from "@/core/session/types";
import { LspStatus } from "../footer-items/lsp-status";

describe("LspStatus", () => {
  it("shows why a server failed", async () => {
    const error = "Could not allocate a loopback port";
    vi.spyOn(API, "get").mockResolvedValue({
      status: "unhealthy",
      servers: [{ serverId: "copilot", status: "crashed", port: null, error }],
    });
    const store = createStore();
    store.set(connectionAtom, { state: ConnectionState.OPEN });
    render(
      <Provider store={store}>
        <TooltipProvider delayDuration={0}>
          <LspStatus />
        </TooltipProvider>
      </Provider>,
    );

    fireEvent.focus(await screen.findByTestId("lsp-status"));

    expect((await screen.findByRole("tooltip")).textContent).toContain(error);
  });
});
