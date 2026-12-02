/* Copyright 2026 Marimo. All rights reserved. */
import React, { memo, Suspense, useMemo, useRef } from "react";
import { type CellId, CellOutputId } from "@/core/cells/ids";
import type { CellOutput } from "@/core/executions";
import type { OutputMessage } from "@/core/kernel/messages";
import { cn } from "@/utils/cn";
import { logNever } from "../../utils/assertNever";
import { ErrorBoundary } from "./boundary/ErrorBoundary";
import { HtmlOutput } from "./output/HtmlOutput";
import { ImageOutput } from "./output/ImageOutput";
import { JsonOutput } from "./output/JsonOutput";
import { MarimoErrorOutput } from "./output/MarimoErrorOutput";
import { TextOutput } from "./output/TextOutput";
import { VideoOutput } from "./output/VideoOutput";

import "./output/Outputs.css";
import { useAtomValue } from "jotai";
import {
  ChevronsDownUpIcon,
  ChevronsUpDownIcon,
  ExpandIcon,
  ShrinkIcon,
} from "lucide-react";
import { tooltipHandler } from "@/components/charts/tooltip";
import { useExpandedOutput } from "@/core/cells/outputs";
import { viewStateAtom } from "@/core/mode";
import { useEventListener } from "@/hooks/useEventListener";
import { useIframeCapabilities } from "@/hooks/useIframeCapabilities";
import { useOverflowDetection } from "@/hooks/useOverflowDetection";
import { LazyRestored } from "@/plugins/core/lazy-restored";
import { OutputCellContext, useOutputCell } from "@/plugins/core/output-cell";
import { createEmbedLoader } from "@/plugins/impl/vega/loader";
import { renderHTML } from "@/plugins/core/RenderHTML";
import { Banner } from "@/plugins/impl/common/error-banner";
import type { TopLevelFacetedUnitSpec } from "@/plugins/impl/data-explorer/queries/types";
import { getContainerWidth } from "@/plugins/impl/vega/utils";
import { useTheme } from "@/theme/useTheme";
import { Events } from "@/utils/events";
import { invariant } from "@/utils/invariant";
import { Logger } from "@/utils/Logger";
import { processMimeBundle } from "@/utils/mime-types";
import { Objects } from "@/utils/objects";
import { LazyVegaEmbed } from "../charts/lazy";
import { ChartLoadingState } from "../data-table/charts/components/chart-states";
import { Button } from "../ui/button";
import { useIsFullScreen } from "../ui/fullscreen";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../ui/tabs";
import { Tooltip } from "../ui/tooltip";
import { CsvViewer } from "./file-tree/renderers";
import { MarimoTracebackOutput } from "./output/MarimoTracebackOutput";
import { renderMimeIcon } from "./renderMimeIcon";

const METADATA_KEY = "__metadata__";

export type MimeType = OutputMessage["mimetype"];

type MimeBundleWithoutMetadata = Record<MimeType, { [key: string]: unknown }>;

type MimeBundle = MimeBundleWithoutMetadata & {
  [METADATA_KEY]?: Record<string, { width?: number; height?: number }>;
};
type MimeBundleOrTuple = MimeBundle | [MimeBundle, { [key: string]: unknown }];

export type OnRefactorWithAI = (opts: {
  prompt: string;
  triggerImmediately: boolean;
}) => void;

/**
 * Renders an output based on an OutputMessage.
 */
export const OutputRenderer: React.FC<{
  message: Pick<
    CellOutput,
    "channel" | "data" | "mimetype" | "code" | "traceback_format"
  >;
  cellId?: CellId;
  onRefactorWithAI?: OnRefactorWithAI;
  wrapText?: boolean;
  alwaysSanitizeHtml?: boolean;
  metadata?: { width?: number; height?: number };
  renderFallback?: (mimetype: MimeType) => React.ReactNode;
}> = memo((props) => {
  const {
    message,
    onRefactorWithAI,
    cellId,
    wrapText,
    alwaysSanitizeHtml = false,
    metadata,
    renderFallback,
  } = props;
  const { theme } = useTheme();
  const outputCell = useOutputCell();

  // Memoize parsing the json data
  const parsedJsonData = useMemo(() => {
    const data = message.data;
    switch (message.mimetype) {
      case "application/json":
      case "application/vnd.marimo+mimebundle":
      case "application/vnd.vegalite.v5+json":
      case "application/vnd.vega.v5+json":
      case "application/vnd.vegalite.v6+json":
      case "application/vnd.vega.v6+json":
        return typeof data === "string" ? JSON.parse(data) : data;
      default:
        return;
    }
  }, [message.mimetype, message.data]);

  const vegaLoader = useMemo(() => {
    switch (message.mimetype) {
      case "application/vnd.vegalite.v5+json":
      case "application/vnd.vega.v5+json":
      case "application/vnd.vegalite.v6+json":
      case "application/vnd.vega.v6+json":
        return createEmbedLoader(parsedJsonData ?? {}, outputCell);
      default:
        return undefined;
    }
  }, [message.mimetype, parsedJsonData, outputCell]);

  const { channel, data, mimetype } = message;

  if (data == null) {
    return null;
  }

  // TODO(akshayka): audio; pdf; text/csv; excel?; text/css; text/javascript
  switch (mimetype) {
    case "text/html":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      // We don't sanitize HTML in text/html to allow for iframes or rich javascript content.
      return (
        <HtmlOutput
          className={channel}
          html={data}
          alwaysSanitizeHtml={alwaysSanitizeHtml}
        />
      );

    case "text/plain":
    case "text/password":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      return <TextOutput channel={channel} text={data} wrapText={wrapText} />;

    case "application/json":
      // TODO: format is 'auto', but should make configurable once cells can
      // support config
      return (
        <JsonOutput className={channel} data={parsedJsonData} format="auto" />
      );
    case "image/png":
    case "image/tiff":
    case "image/avif":
    case "image/bmp":
    case "image/gif":
    case "image/jpeg":
    case "image/svg+xml":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      if (
        mimetype === "image/svg+xml" &&
        !data.startsWith("data:image/svg+xml;base64,")
      ) {
        return renderHTML({ html: data, alwaysSanitizeHtml: true });
      }
      return (
        <ImageOutput
          className={channel}
          src={data}
          alt=""
          width={metadata?.width}
          height={metadata?.height}
        />
      );

    case "video/mp4":
    case "video/mpeg":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      return <VideoOutput className={channel} src={data} />;

    case "application/vnd.marimo+error":
      invariant(Array.isArray(data), "Expected array data");
      return (
        <MarimoErrorOutput cellId={cellId} errors={data} code={message.code} />
      );

    case "application/vnd.marimo+traceback":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      return (
        <MarimoTracebackOutput
          onRefactorWithAI={onRefactorWithAI}
          traceback={data}
          tracebackFormat={message.traceback_format}
          code={message.code}
          cellId={cellId}
        />
      );

    case "text/csv":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      return <CsvViewer contents={data} />;
    case "text/latex":
    case "text/markdown":
      invariant(
        typeof data === "string",
        `Expected string data for mime=${mimetype}. Got ${typeof data}`,
      );
      return (
        <HtmlOutput className={channel} html={data} alwaysSanitizeHtml={true} />
      );
    case "application/vnd.vegalite.v5+json":
    case "application/vnd.vega.v5+json":
    case "application/vnd.vegalite.v6+json":
    case "application/vnd.vega.v6+json":
      return (
        <LazyRestored kind="chart">
          <Suspense fallback={<ChartLoadingState />}>
            <LazyVegaEmbed
              spec={parsedJsonData as TopLevelFacetedUnitSpec}
              data-container-width={getContainerWidth(parsedJsonData)}
              options={{
                loader: vegaLoader,
                theme: theme === "dark" ? "dark" : undefined,
                mode: "vega-lite",
                tooltip: tooltipHandler.call,
                renderer: "canvas",
              }}
            />
          </Suspense>
        </LazyRestored>
      );
    case "application/vnd.marimo+mimebundle":
      return (
        <MimeBundleOutputRenderer
          alwaysSanitizeHtml={alwaysSanitizeHtml}
          channel={channel}
          data={parsedJsonData as Record<MimeType, OutputMessage>}
        />
      );
    case "application/vnd.jupyter.widget-view+json":
      return (
        <Banner kind="warn">
          <b>Jupyter widgets are not supported in marimo.</b> <br />
          Please migrate this widget to{" "}
          <a
            href="https://github.com/manzt/anywidget"
            target="_blank"
            rel="noopener noreferrer"
            className="underline hover:text-(--amber-12)"
          >
            anywidget
          </a>
          .
        </Banner>
      );
    default:
      logNever(mimetype);
      if (renderFallback) {
        return renderFallback(mimetype);
      }
      return (
        <div className="text-destructive">Unsupported mimetype: {mimetype}</div>
      );
  }
});
OutputRenderer.displayName = "OutputRenderer";

/**
 * Renders a mimebundle output.
 */
const MimeBundleOutputRenderer: React.FC<{
  channel: OutputMessage["channel"];
  data: MimeBundleOrTuple;
  cellId?: CellId;
  alwaysSanitizeHtml: boolean;
}> = memo(({ data, channel, cellId, alwaysSanitizeHtml }) => {
  const mimebundle = Array.isArray(data) ? data[0] : data;
  const { mode } = useAtomValue(viewStateAtom);
  const appView = mode === "present" || mode === "read";

  // Extract metadata if present (e.g., to maintain a constant display size regardless of DPI/PPI)
  const metadata = mimebundle[METADATA_KEY];

  // Filter out metadata from the mime entries and type narrow
  const rawEntries = Objects.entries(mimebundle as Record<string, unknown>)
    .filter(([key]) => key !== METADATA_KEY)
    .map(([mime, data]) => [mime, data] as [MimeType, OutputMessage["data"]]);

  // Apply precedence ordering and hiding rules
  const { entries: mimeEntries } = processMimeBundle(rawEntries);

  // If there is none, return null
  const first = mimeEntries[0]?.[0];
  if (!first) {
    return null;
  }

  // If there is only one mime type, render it directly
  if (mimeEntries.length === 1) {
    return (
      <OutputRenderer
        alwaysSanitizeHtml={alwaysSanitizeHtml}
        cellId={cellId}
        message={{
          channel: channel,
          data: mimeEntries[0][1],
          mimetype: first,
        }}
        metadata={metadata?.[first]}
      />
    );
  }

  return (
    <Tabs defaultValue={first} orientation="vertical">
      <div className="flex">
        <TabsList
          className={cn(
            "self-start max-h-none flex flex-col gap-2 mr-3 shrink-0",
            appView && "mt-4",
          )}
        >
          {mimeEntries.map(([mime]) => (
            <TabsTrigger
              key={mime}
              value={mime}
              className="flex items-center space-x-2"
            >
              <Tooltip delayDuration={200} content={mime} side="right">
                <span>{renderMimeIcon(mime)}</span>
              </Tooltip>
            </TabsTrigger>
          ))}
        </TabsList>
        <div className="flex-1 w-full">
          {mimeEntries.map(([mime, output]) => (
            <TabsContent key={mime} value={mime}>
              <ErrorBoundary>
                <OutputRenderer
                  alwaysSanitizeHtml={alwaysSanitizeHtml}
                  cellId={cellId}
                  message={{
                    channel: channel,
                    data: output,
                    mimetype: mime,
                  }}
                  metadata={metadata?.[mime]}
                />
              </ErrorBoundary>
            </TabsContent>
          ))}
        </div>
      </div>
    </Tabs>
  );
});
MimeBundleOutputRenderer.displayName = "MimeBundleOutputRenderer";

interface OutputAreaProps {
  output: CellOutput | null;
  cellId: CellId;
  stale: boolean;
  loading: boolean;
  /**
   * Whether to allow expanding the output
   * This shows the expand button and allows the user to expand the output
   */
  allowExpand: boolean;
  /**
   * Whether to force expand the output
   * When true, there will be no expand button and the output will be expanded.
   */
  forceExpand?: boolean;
  className?: string;
}

export const OutputArea = React.memo(
  ({
    output,
    cellId,
    stale,
    loading,
    allowExpand,
    forceExpand,
    className,
  }: OutputAreaProps) => {
    if (output == null) {
      return null;
    }
    if (output.channel === "output" && output.data === "") {
      return null;
    }

    // TODO(akshayka): More descriptive title
    // 1. This output is stale (this cell has been edited but not run)
    // 2. This output is stale (this cell is queued to run)
    // 3. This output is stale (its inputs have changed)
    const title = stale ? "This output is stale" : undefined;
    const Container = allowExpand ? ExpandableOutput : Div;

    return (
      <ErrorBoundary>
        <Container
          title={title}
          cellId={cellId}
          forceExpand={forceExpand}
          id={CellOutputId.create(cellId)}
          className={cn(
            stale && "marimo-output-stale",
            loading && "marimo-output-loading",
            className,
          )}
        >
          <OutputCellContext value={cellId}>
            <OutputRenderer cellId={cellId} message={output} />
          </OutputCellContext>
        </Container>
      </ErrorBoundary>
    );
  },
);
OutputArea.displayName = "OutputArea";

const Div = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<"div">
>((props, ref) => <div ref={ref} {...props} />);
Div.displayName = "Div";

function exitFullscreen() {
  document.exitFullscreen().catch((error) => {
    Logger.warn("Failed to exit fullscreen", error);
  });
}

/**
 * Detects if there is overflow in the output area and adds a button to optionally expand
 */
const ExpandableOutput = React.memo(
  ({
    cellId,
    children,
    forceExpand,
    ...props
  }: React.HTMLProps<HTMLDivElement> & {
    cellId: CellId;
    forceExpand?: boolean;
  }) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const [isExpanded, setIsExpanded] = useExpandedOutput(cellId);
    const isOverflowing = useOverflowDetection(containerRef);
    const { hasFullscreen } = useIframeCapabilities();
    const isFullscreen = useIsFullScreen(containerRef);

    // Not every host exits fullscreen on Escape by itself. A null target keeps
    // the listener off every output that is not fullscreen.
    useEventListener(isFullscreen ? document : null, "keydown", (event) => {
      if (event.key !== "Escape" || !document.fullscreenElement) {
        return;
      }
      exitFullscreen();
    });

    return (
      <>
        <div>
          <div className="relative print:hidden">
            <div className="absolute -right-9 top-1 z-1 flex flex-col gap-1">
              {hasFullscreen && (
                <Tooltip content="Fullscreen" side="left">
                  <Button
                    data-testid="fullscreen-output-button"
                    className="hover-action hover:bg-muted p-1 hover:border-border border border-transparent"
                    onClick={async () => {
                      await containerRef.current?.requestFullscreen();
                    }}
                    onMouseDown={Events.preventFocus}
                    size="xs"
                    variant="text"
                  >
                    <ExpandIcon
                      className="size-4 opacity-60 hover:opacity-80"
                      strokeWidth={1.25}
                    />
                  </Button>
                </Tooltip>
              )}
              {(isOverflowing || isExpanded) && !forceExpand && (
                <Button
                  data-testid="expand-output-button"
                  className={cn(
                    "hover:border-border border border-transparent hover:bg-muted",
                    // Force show button if expanded
                    !isExpanded && "hover-action",
                  )}
                  onClick={() => setIsExpanded(!isExpanded)}
                  size="xs"
                  variant="text"
                >
                  {isExpanded ? (
                    <Tooltip content="Collapse output" side="left">
                      <ChevronsDownUpIcon className="h-4 w-4" />
                    </Tooltip>
                  ) : (
                    <Tooltip content="Expand output" side="left">
                      <ChevronsUpDownIcon className="h-4 w-4 opacity-60" />
                    </Tooltip>
                  )}
                </Button>
              )}
            </div>
          </div>
          <div
            {...props}
            data-cell-role="output"
            className={cn(
              "relative fullscreen:bg-background fullscreen:flex fullscreen:items-center fullscreen:justify-center",
              "fullscreen:items-center-safe",
              props.className,
            )}
            ref={containerRef}
            style={
              isExpanded || forceExpand ? { maxHeight: "none" } : undefined
            }
          >
            {/* Fullscreen paints this element only, and the action buttons sit
                outside it. A host does not always draw an exit overlay, so the
                output carries its own exit control. */}
            {isFullscreen && (
              <Tooltip content="Exit fullscreen" side="left">
                <Button
                  data-testid="exit-fullscreen-output-button"
                  aria-label="Exit fullscreen"
                  className="absolute right-2 top-2 z-2 p-1 bg-background/90 border border-border hover:bg-muted print:hidden"
                  onClick={exitFullscreen}
                  size="xs"
                  variant="text"
                >
                  <ShrinkIcon
                    className="size-4 opacity-60 hover:opacity-80"
                    strokeWidth={1.25}
                  />
                </Button>
              </Tooltip>
            )}
            {children}
          </div>
        </div>
        <div className="increase-pointer-area-x contents print:hidden" />
      </>
    );
  },
);

ExpandableOutput.displayName = "ExpandableOutput";
