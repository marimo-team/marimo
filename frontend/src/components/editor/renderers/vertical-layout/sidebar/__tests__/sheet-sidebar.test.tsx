/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SheetMenu } from "../sheet-sidebar";

vi.mock("../sidebar-slot", () => ({
  SidebarSlot: () => (
    <nav>
      <a href="#page2">
        <span>Page 2</span>
      </a>
      <a href="#page3" target="_self">
        Page 3
      </a>
      <a href="https://marimo.io" target="_blank" rel="noreferrer">
        External
      </a>
      <a href="#download" download="data.csv">
        Download
      </a>
      <a href="#cancelled" onClick={(event) => event.preventDefault()}>
        Cancelled
      </a>
      <button type="button">Update filter</button>
      <div
        data-testid="shadow-nav"
        ref={(element) => {
          if (element && !element.shadowRoot) {
            element.attachShadow({ mode: "open" }).innerHTML =
              '<a href="#shadow"><span>Shadow page</span></a>';
          }
        }}
      />
    </nav>
  ),
}));

function openSidebar() {
  render(<SheetMenu openWidth="288px" />);
  fireEvent.click(screen.getByRole("button"));
  expect(screen.getByRole("dialog")).toBeVisible();
}

describe("SheetMenu", () => {
  it("closes for navigation inside a plugin shadow root", () => {
    openSidebar();
    const label = screen
      .getByTestId("shadow-nav")
      .shadowRoot?.querySelector("span");
    expect(label).not.toBeNull();
    if (!label) {
      throw new Error("Missing shadow link");
    }
    fireEvent.click(label, { composed: true });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
  it.each(["Page 2", "Page 3"])(
    "closes on navigation to %s and can reopen",
    (name) => {
      openSidebar();
      fireEvent.click(screen.getByText(name));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole("button"));
      expect(screen.getByRole("dialog")).toBeVisible();
    },
  );

  it("closes on a keyboard-generated click of a navigation link", () => {
    openSidebar();
    screen.getByRole("link", { name: "Page 2" }).focus();
    fireEvent.click(screen.getByRole("link", { name: "Page 2" }), {
      detail: 0,
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it.each(["External", "Download", "Cancelled", "Update filter"])(
    "stays open on %s",
    (name) => {
      openSidebar();
      fireEvent.click(screen.getByText(name));
      expect(screen.getByRole("dialog")).toBeVisible();
    },
  );

  it.each([
    { ctrlKey: true },
    { metaKey: true },
    { shiftKey: true },
    { altKey: true },
    { button: 1 },
  ])("stays open on modified navigation: %j", (options) => {
    openSidebar();
    fireEvent.click(screen.getByText("Page 2"), options);
    expect(screen.getByRole("dialog")).toBeVisible();
  });
});
