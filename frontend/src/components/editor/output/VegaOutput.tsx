/* Copyright 2026 Marimo. All rights reserved. */

import { Suspense, useMemo, useState } from "react";
import type { VegaEmbedProps } from "react-vega";
import { LazyVegaEmbed } from "@/components/charts/lazy";
import { tooltipHandler } from "@/components/charts/tooltip";
import { ChartLoadingState } from "@/components/data-table/charts/components/chart-states";
import { useDeepCompareMemoize } from "@/hooks/useDeepCompareMemoize";
import type { TopLevelFacetedUnitSpec } from "@/plugins/impl/data-explorer/queries/types";
import { useOutputCell } from "@/plugins/core/output-cell";
import { createEmbedLoader } from "@/plugins/impl/vega/loader";
import { getContainerWidth } from "@/plugins/impl/vega/utils";
import { useTheme } from "@/theme/useTheme";

export function VegaOutput({ spec }: { spec: TopLevelFacetedUnitSpec }) {
  const { theme } = useTheme();
  const outputCell = useOutputCell();
  const stableSpec = useDeepCompareMemoize(spec);
  const loader = useMemo(
    () => createEmbedLoader(stableSpec, outputCell),
    [stableSpec, outputCell],
  );
  const embed = useDeepCompareMemoize({
    spec: stableSpec,
    options: {
      loader,
      theme: theme === "dark" ? "dark" : undefined,
      mode: "vega-lite",
      tooltip: tooltipHandler.call,
      renderer: "canvas",
    },
  } satisfies VegaEmbedProps);
  const [rendered, setRendered] = useState<typeof embed>();
  return (
    <Suspense fallback={<ChartLoadingState />}>
      <LazyVegaEmbed
        {...embed}
        onEmbed={() => setRendered(embed)}
        data-marimo-vega-ready={rendered === embed || undefined}
        data-container-width={getContainerWidth(spec)}
      />
    </Suspense>
  );
}
