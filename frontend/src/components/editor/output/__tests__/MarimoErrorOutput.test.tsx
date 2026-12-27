/* Copyright 2026 Marimo. All rights reserved. */

import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { cellId } from "@/__tests__/branded";
import { MarimoErrorOutput } from "../MarimoErrorOutput";

it("shows the stop reason and links to the upstream cell", () => {
  const { container } = render(
    <MarimoErrorOutput
      cellId={undefined}
      errors={[
        {
          type: "ancestor-stopped",
          raising_cell: cellId("source"),
          msg: "An ancestor was stopped with `mo.stop`: ",
        },
      ]}
    />,
  );
  expect(screen.getByText("Cell skipped")).toBeVisible();
  expect(container).toHaveTextContent(
    /An ancestor was stopped with mo\.stop\s*Upstream cell/,
  );
  expect(screen.getByRole("link")).toHaveAttribute("href", "#cell-source");
});
