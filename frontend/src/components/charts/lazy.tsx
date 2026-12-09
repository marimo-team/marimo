/* Copyright 2026 Marimo. All rights reserved. */

import React from "react";

/**
 * Vega-Lite 6.5 emits container:resize signals for responsive charts. Vega
 * observes each host directly, including when a hidden chart becomes visible.
 * Dispatching window.resize here would rerun every responsive view.
 */
export const LazyVegaEmbed = React.lazy(() =>
  import("react-vega").then((m) => ({
    default: m.VegaEmbed,
  })),
);
