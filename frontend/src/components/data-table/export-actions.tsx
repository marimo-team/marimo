/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue } from "jotai";
import {
  AlertCircleIcon,
  BracesIcon,
  BrickWallIcon,
  ChevronRightIcon,
  ClipboardCopyIcon,
  DownloadIcon,
  FileTextIcon,
  InfoIcon,
  MapIcon,
  TableIcon,
} from "lucide-react";
import React from "react";
import { useNumberFormatter } from "react-aria";
import useEvent from "react-use-event-hook";
import { downloadSizeLimitAtom } from "./download-policy/atoms";
import type {
  DownloadAsArgs,
  DownloadAsOptions,
  DownloadFormat,
  ExportMetadata,
  GetExportMetadata,
} from "./schemas";
import { useAsyncData } from "@/hooks/useAsyncData";
import { useStateForKey } from "@/hooks/useStateForKey";
import { logNever } from "@/utils/assertNever";
import { cn } from "@/utils/cn";
import { copyToClipboard } from "@/utils/copy";
import { downloadByURL, withLoadingToast } from "@/utils/download";
import { prettyError } from "@/utils/errors";
import { Filenames } from "@/utils/filenames";
import {
  jsonParseWithSpecialChar,
  jsonToMarkdown,
} from "@/utils/json/json-parser";
import { MissingPackagePrompt } from "../datasources/missing-package-prompt";
import { Alert, AlertDescription, AlertTitle } from "../ui/alert";
import { Button } from "../ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../ui/dialog";
import { Label } from "../ui/label";
import { NativeSelect } from "../ui/native-select";
import { Switch } from "../ui/switch";
import { Tooltip } from "../ui/tooltip";
import { toast } from "../ui/use-toast";

const EXPORT_OPTIONS = [
  {
    label: "CSV",
    format: "csv",
    description: "Comma-separated values",
    icon: TableIcon,
    canDownload: true,
    canCopy: true,
  },
  {
    label: "TSV",
    format: "tsv",
    description: "Best for Excel and Google Sheets",
    icon: TableIcon,
    canDownload: true,
    canCopy: true,
  },
  {
    label: "JSON",
    format: "json",
    description: "Raw JSON data",
    icon: BracesIcon,
    canDownload: true,
    canCopy: true,
  },
  {
    label: "Parquet",
    format: "parquet",
    description: "Columnar binary format",
    icon: BrickWallIcon,
    canDownload: true,
    canCopy: false,
  },
  {
    label: "GeoJSON",
    format: "geojson",
    description: "Geometry in longitude and latitude",
    icon: MapIcon,
    canDownload: true,
    canCopy: true,
  },
  {
    label: "Markdown",
    format: "markdown",
    description: "Preserves hyperlinks and formatting",
    icon: FileTextIcon,
    canDownload: false,
    canCopy: true,
  },
] as const;

type ExportFormat = (typeof EXPORT_OPTIONS)[number]["format"];
type CopyFormat = Exclude<ExportFormat, "parquet">;
type GeographicFormat = "parquet" | "geojson";

const isGeographic = (format: ExportFormat): format is GeographicFormat =>
  format === "parquet" || format === "geojson";
type ExportAction =
  | { destination: "download"; format: DownloadFormat }
  | { destination: "copy"; format: CopyFormat };

type ExportFailure =
  | {
      kind: "error";
      title: string;
      description: string;
      action: ExportAction;
    }
  | {
      kind: "missing-packages";
      description?: string | null;
      packages: string[];
      action: ExportAction;
    };

// Each clipboard-copy format fetches from a backend download format, then
// transforms the payload client-side as needed.
const COPY_SOURCE_FORMAT: Record<CopyFormat, DownloadFormat> = {
  csv: "csv",
  tsv: "tsv",
  json: "json",
  geojson: "geojson",
  markdown: "json",
};

const SEPARATORS = [
  { value: ",", label: "Comma" },
  { value: ";", label: "Semicolon" },
  { value: "|", label: "Pipe" },
] as const;

const ENCODINGS = [
  { value: "utf-8", label: "UTF-8" },
  { value: "utf-8-sig", label: "UTF-8 with BOM" },
  { value: "latin-1", label: "Latin-1" },
] as const;

type Encoding = (typeof ENCODINGS)[number]["value"];

interface DelimitedSettings {
  encoding: Encoding;
  decimalComma?: boolean;
}

interface ExportOverrides {
  csv: DelimitedSettings & { separator?: string };
  tsv: DelimitedSettings;
  json: { ensureAscii: boolean };
}

interface ExportSettings extends ExportOverrides {
  csv: DelimitedSettings & { separator: string };
}

const DEFAULT_SETTINGS: ExportOverrides = {
  csv: { encoding: "utf-8" },
  tsv: { encoding: "utf-8" },
  json: { ensureAscii: true },
};

function useExportSettings(downloadCsvSeparator: string | null | undefined) {
  const [overrides, setOverrides] = React.useState(DEFAULT_SETTINGS);
  const formatter = useNumberFormatter();
  const decimalComma = React.useMemo(
    () =>
      formatter
        .formatToParts(1.1)
        .some((part) => part.type === "decimal" && part.value === ","),
    [formatter],
  );

  // Keep widget defaults out of the request so the backend can apply them.
  const requestSettings = decimalComma
    ? {
        csv: {
          decimalComma,
          ...(downloadCsvSeparator == null && { separator: ";" }),
          ...overrides.csv,
        },
        tsv: { decimalComma, ...overrides.tsv },
        json: overrides.json,
      }
    : overrides;
  const settings: ExportSettings = {
    ...requestSettings,
    csv: { separator: downloadCsvSeparator ?? ",", ...requestSettings.csv },
  };
  return { settings, requestSettings, setOverrides };
}

type ConfigurableFormat = keyof ExportSettings;

const isConfigurable = (format: ExportFormat): format is keyof ExportSettings =>
  format in DEFAULT_SETTINGS;

/**
 * Leave unset fields to the widget. Explicit commas and decimal points
 * must still override the widget and locale defaults.
 *
 * Clipboard copies never send an encoding. The browser decodes the fetched
 * payload as UTF-8, so any other encoding would corrupt the copied text.
 */
function requestOptions(
  settings: ExportOverrides,
  format: DownloadFormat,
  destination: ExportAction["destination"],
): DownloadAsOptions | undefined {
  const options: DownloadAsOptions = {};
  switch (format) {
    case "csv":
    case "tsv": {
      const delimited = settings[format];
      if (format === "csv" && settings.csv.separator !== undefined) {
        options.separator = settings.csv.separator;
      }
      if (delimited.decimalComma !== undefined) {
        options.decimal_comma = delimited.decimalComma;
      }
      if (
        destination === "download" &&
        delimited.encoding !== DEFAULT_SETTINGS[format].encoding
      ) {
        options.encoding = delimited.encoding;
      }
      break;
    }
    case "json":
      if (settings.json.ensureAscii !== DEFAULT_SETTINGS.json.ensureAscii) {
        options.ensure_ascii = settings.json.ensureAscii;
      }
      break;
    case "parquet":
    case "geojson":
      break;
    default:
      logNever(format);
  }
  return Object.keys(options).length > 0 ? options : undefined;
}

const labelForValue = (
  items: ReadonlyArray<{ value: string; label: string }>,
  value: string,
): string => items.find((item) => item.value === value)?.label ?? value;

function separatorLabel(separator: string): string {
  if (separator === "\t") {
    return "Tab";
  }
  if (separator === " ") {
    return "Space";
  }
  return labelForValue(SEPARATORS, separator);
}

/** Short summary of the current settings, shown next to the format label. */
function settingsSummary(
  settings: ExportSettings,
  format: ExportFormat,
): string | null {
  switch (format) {
    case "csv":
    case "tsv": {
      const delimited = settings[format];
      return [
        ...(format === "csv" ? [separatorLabel(settings.csv.separator)] : []),
        labelForValue(ENCODINGS, delimited.encoding),
        ...(delimited.decimalComma ? ["Decimal comma"] : []),
      ].join(" · ");
    }
    case "json":
      return settings.json.ensureAscii
        ? "Escapes non-ASCII"
        : "Keeps non-ASCII";
    case "parquet":
    case "geojson":
    case "markdown":
      return null;
    default:
      logNever(format);
      return null;
  }
}

export interface ExportActionProps {
  downloadAs: DownloadAsArgs;
  downloadCsvSeparator?: string | null;
  getExportMetadata?: GetExportMetadata;
  metadataSource?: unknown;
  // JSON-serialized size of the currently-rendered data. Used together with
  // downloadSizeLimitAtom to disable the Export button when a host (e.g.,
  // marimo-lsp inside VS Code) declares a download size cap. Null/undefined
  // means "no info" and the gate stays disabled (fail-open).
  sizeBytes?: number | null;
  sizeBytesIsLoading?: boolean;
}

const labelForFormat = (
  format: ExportFormat | DownloadFormat,
  hasGeometry = false,
): string =>
  format === "parquet" && hasGeometry
    ? "GeoParquet"
    : (EXPORT_OPTIONS.find((option) => option.format === format)?.label ??
      format);

const failureTitleForAction = (action: ExportAction): string =>
  action.destination === "download"
    ? "Failed to download"
    : "Failed to copy to clipboard";

const failureDescription = (error: unknown): string =>
  typeof error === "string" ? error : prettyError(error);

const OBSOLETE_GEOMETRY_MESSAGE =
  "The selected geometry is no longer available. Choose another geometry to export.";

type GeographicBlocker =
  | "format-unavailable"
  | "geometry-required"
  | "choose-geometry"
  | "obsolete-geometry"
  | "missing-crs";

/**
 * Find the first reason that a geographic export cannot start with the
 * selected geometry. The dialog uses it to disable a format, and the retry
 * after a package installation uses it to decide whether to export.
 */
function geographicBlocker(
  metadata: ExportMetadata,
  format: GeographicFormat,
  geometryColumn: string | null,
): GeographicBlocker | null {
  if (metadata.formats[format]?.available === false) {
    return "format-unavailable";
  }
  const selected = metadata.geometry_columns.find(
    (column) => column.name === geometryColumn,
  );
  if (geometryColumn !== null && !selected) {
    return "obsolete-geometry";
  }
  if (metadata.geometry_columns.length === 0) {
    return format === "geojson" ? "geometry-required" : null;
  }
  if (!selected) {
    return "choose-geometry";
  }
  if (format === "geojson" && !selected.crs) {
    return "missing-crs";
  }
  return null;
}

const geometryDisplayName = (name: string | null): string | null =>
  name === "" ? "(unnamed geometry)" : name;

function geographicBlockerReason(
  blocker: GeographicBlocker | null,
  formatLabel: string,
  geometryColumn: string | null,
): string | null {
  switch (blocker) {
    case "choose-geometry":
      return `Choose a primary geometry column to export ${formatLabel}.`;
    case "obsolete-geometry":
      return OBSOLETE_GEOMETRY_MESSAGE;
    case "missing-crs":
      return `Geometry column ${geometryDisplayName(geometryColumn)} needs a CRS for GeoJSON export. Declare its source CRS in Python before exporting.`;
    case "format-unavailable":
    case "geometry-required":
    case null:
      return null;
    default:
      logNever(blocker);
      return null;
  }
}

/**
 * One open dialog for one table source. Closing the dialog or replacing the
 * source creates a new context, and work started under an older context must
 * not change the dialog or start an export.
 */
interface ExportContext {
  source: unknown;
}

export const ExportActions: React.FC<ExportActionProps> = (props) => {
  const { getExportMetadata, metadataSource, downloadCsvSeparator } = props;
  const [exportDialogOpen, setExportDialogOpen] = React.useState(false);
  const { settings, requestSettings, setOverrides } =
    useExportSettings(downloadCsvSeparator);
  const [exportContext, setExportContext] = React.useState<ExportContext>(
    () => ({ source: metadataSource }),
  );
  if (exportContext.source !== metadataSource) {
    setExportContext({ source: metadataSource });
  }
  const [failure, setFailure] = useStateForKey<ExportFailure | null>(
    exportContext,
    () => null,
  );
  const mounted = React.useRef(false);
  const isCurrentContext = useEvent(
    (context: ExportContext) => mounted.current && context === exportContext,
  );
  const metadataRequest = useAsyncData(async () => {
    if (!exportDialogOpen || !getExportMetadata) {
      return null;
    }
    return { context: exportContext, metadata: await getExportMetadata({}) };
  }, [exportDialogOpen, getExportMetadata, exportContext]);
  // The hook keeps earlier data while it reloads and after a failure. Only a
  // completed response for the current context can enable an export.
  const metadata =
    metadataRequest.status === "success" &&
    metadataRequest.data?.context === exportContext
      ? metadataRequest.data.metadata
      : null;
  const metadataError =
    metadataRequest.status === "error"
      ? failureDescription(metadataRequest.error)
      : null;
  const [geometryColumn, setGeometryColumn] = React.useState<string | null>(
    null,
  );
  const [reconciledMetadata, setReconciledMetadata] =
    React.useState<ExportMetadata | null>(null);
  if (metadata !== reconciledMetadata) {
    setReconciledMetadata(metadata);
    if (metadata) {
      setGeometryColumn((current) =>
        current !== null &&
        metadata.geometry_columns.some((column) => column.name === current)
          ? current
          : metadata.default_geometry_column,
      );
    }
  }
  const hasGeometry = !!metadata?.geometry_columns.length;
  const [expandedFormat, setExpandedFormat] = React.useState<
    ConfigurableFormat | GeographicFormat | null
  >(null);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  const dialogRef = React.useRef<HTMLDivElement>(null);
  const latestActionId = React.useRef(0);
  React.useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      latestActionId.current += 1;
    };
  }, []);
  React.useEffect(() => {
    latestActionId.current += 1;
  }, [metadataSource]);
  const policy = useAtomValue(downloadSizeLimitAtom);
  const overLimit = !!(
    policy &&
    props.sizeBytes != null &&
    props.sizeBytes > policy.limitBytes
  );
  const disabled = !!(policy && (props.sizeBytesIsLoading || overLimit));
  const tooltipContent = !disabled
    ? "Export"
    : props.sizeBytesIsLoading
      ? "Checking download size…"
      : policy?.unavailableMessage;

  const button = (
    <Button
      ref={triggerRef}
      data-testid="export-button"
      size="xs"
      variant="text"
      disabled={disabled}
      className={cn(
        "print:hidden text-xs gap-1",
        exportDialogOpen ? "text-primary" : "text-muted-foreground",
      )}
    >
      <DownloadIcon className="w-3.5 h-3.5" />
      Export
    </Button>
  );

  const handleDialogOpenChange = (open: boolean) => {
    setExportDialogOpen(open);
    if (!open) {
      latestActionId.current += 1;
      setExpandedFormat(null);
      setOverrides(DEFAULT_SETTINGS);
      setGeometryColumn(null);
      setExportContext({ source: metadataSource });
    }
  };

  const beginAction = () => {
    const actionId = latestActionId.current + 1;
    latestActionId.current = actionId;
    setFailure(null);
    return actionId;
  };

  const setActionFailure = (actionId: number, nextFailure: ExportFailure) => {
    if (actionId === latestActionId.current) {
      setFailure(nextFailure);
    }
  };

  const resolveDownloadUrl = async (
    format: DownloadFormat,
    action: ExportAction,
    actionId: number,
  ): Promise<{
    url: string;
    filename: string;
  } | null> => {
    const options = requestOptions(requestSettings, format, action.destination);
    const request = {
      format,
      ...(options ? { options } : {}),
      ...(isGeographic(format) && geometryColumn !== null
        ? { geometry_column: geometryColumn }
        : {}),
    };
    const response = await props.downloadAs(request);
    if (actionId !== latestActionId.current) {
      return null;
    }

    if (response.missing_packages && response.missing_packages.length > 0) {
      setActionFailure(actionId, {
        kind: "missing-packages",
        packages: response.missing_packages,
        description: response.error,
        action,
      });
      return null;
    }

    if (response.error || response.code || !response.url) {
      setActionFailure(actionId, {
        kind: "error",
        title: failureTitleForAction(action),
        description: response.error ?? "The export did not produce a file.",
        action,
      });
      return null;
    }

    return {
      url: response.url,
      filename: response.filename,
    };
  };

  const handleDownload = async (format: DownloadFormat) => {
    const action: ExportAction = { destination: "download", format };
    const actionId = beginAction();
    const label = labelForFormat(format, hasGeometry);
    try {
      const ok = await withLoadingToast(
        `Preparing ${label} export...`,
        async () => {
          const result = await resolveDownloadUrl(format, action, actionId);
          if (!result) {
            return false;
          }
          if (actionId !== latestActionId.current) {
            return false;
          }
          const rawName = (result.filename ?? "").trim();
          const baseName = Filenames.withoutExtension(rawName) || "download";
          const downloadName = `${baseName}.${format}`;
          // Append ?download=1 so the server returns Content-Disposition: attachment.
          // This forces a save even when <a download> is ignored — e.g., inside
          // sandboxed iframes that lack `allow-downloads`. Skip for data: URLs
          // (used in pyodide/wasm) since query params would corrupt the payload.
          let downloadUrl = result.url;
          if (!downloadUrl.startsWith("data:")) {
            const separator = downloadUrl.includes("?") ? "&" : "?";
            const params = new URLSearchParams({
              download: "1",
              filename: downloadName,
            });
            downloadUrl = `${downloadUrl}${separator}${params.toString()}`;
          }
          downloadByURL(downloadUrl, downloadName);
          return true;
        },
      );
      if (ok) {
        toast({ title: `${label} download started` });
      }
    } catch (error) {
      setActionFailure(actionId, {
        kind: "error",
        title: failureTitleForAction(action),
        description: failureDescription(error),
        action,
      });
    }
  };

  const handleClipboardCopy = async (
    format: CopyFormat,
    action: ExportAction,
    actionId: number,
  ) => {
    await withLoadingToast(
      `Preparing ${labelForFormat(format, hasGeometry)} for clipboard...`,
      async () => {
        const sourceFormat = COPY_SOURCE_FORMAT[format];
        const result = await resolveDownloadUrl(sourceFormat, action, actionId);
        if (!result) {
          return;
        }

        let text: string;
        switch (format) {
          case "tsv":
          case "csv":
          case "geojson":
            text = await fetchText(result.url);
            break;
          case "json": {
            const json = await fetchJson(result.url);
            text = JSON.stringify(json, null, 2);
            break;
          }
          case "markdown": {
            const json = await fetchJson(result.url);
            text = jsonToMarkdown(json);
            break;
          }
          default:
            logNever(format);
            return;
        }

        if (actionId !== latestActionId.current) {
          return;
        }
        await copyToClipboard(text);
        toast({
          title: "Copied to clipboard",
        });
        handleDialogOpenChange(false);
      },
    );
  };

  const handleCopyAction = async (format: CopyFormat) => {
    const action: ExportAction = { destination: "copy", format };
    const actionId = beginAction();
    try {
      await handleClipboardCopy(format, action, actionId);
    } catch (error) {
      setActionFailure(actionId, {
        kind: "error",
        title: failureTitleForAction(action),
        description: failureDescription(error),
        action,
      });
    }
  };

  const retryAction = (action: ExportAction) => {
    if (action.destination === "download") {
      void handleDownload(action.format);
    } else {
      void handleCopyAction(action.format);
    }
  };

  // Package installation can finish after the dialog closes or the source
  // changes, so the retry carries the context in which installation began.
  const retryAfterInstall = useEvent(
    async (action: ExportAction, context: ExportContext) => {
      if (!isCurrentContext(context)) {
        return;
      }
      if (!isGeographic(action.format) || !getExportMetadata) {
        retryAction(action);
        return;
      }
      const actionId = latestActionId.current;
      const isCurrent = () =>
        isCurrentContext(context) && actionId === latestActionId.current;
      let result: ExportMetadata;
      try {
        result = await getExportMetadata({});
      } catch {
        if (isCurrent()) {
          metadataRequest.refetch();
        }
        return;
      }
      if (!isCurrent()) {
        return;
      }
      // Validation reads its own response, so a display refresh cannot
      // start an export that this check rejected.
      metadataRequest.refetch();
      const blocker = geographicBlocker(result, action.format, geometryColumn);
      switch (blocker) {
        case null:
          retryAction(action);
          return;
        case "obsolete-geometry":
          setGeometryColumn(result.default_geometry_column);
          setActionFailure(actionId, {
            kind: "error",
            title: failureTitleForAction(action),
            description: OBSOLETE_GEOMETRY_MESSAGE,
            action,
          });
          return;
        case "choose-geometry":
          return;
        case "format-unavailable":
        case "geometry-required":
        case "missing-crs":
          setFailure(null);
          return;
        default:
          logNever(blocker);
      }
    },
  );

  const createInstallRetry = (action: ExportAction) => {
    const context = exportContext;
    return () => {
      void retryAfterInstall(action, context);
    };
  };

  const toggleExpanded = (format: ExportFormat) => {
    if (!isConfigurable(format) && !(isGeographic(format) && hasGeometry)) {
      return;
    }
    setExpandedFormat((current) => (current === format ? null : format));
  };

  return (
    <Dialog open={exportDialogOpen} onOpenChange={handleDialogOpenChange}>
      <Tooltip content={tooltipContent}>
        {disabled ? (
          // Keep the host-limit reason reachable when the nested button is disabled.
          // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex
          <span tabIndex={0} className="inline-flex">
            {button}
          </span>
        ) : (
          <DialogTrigger asChild={true}>{button}</DialogTrigger>
        )}
      </Tooltip>
      <DialogContent
        ref={dialogRef}
        className="print:hidden gap-4 sm:max-w-[540px]"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          dialogRef.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          triggerRef.current?.focus();
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            handleDialogOpenChange(false);
          }
        }}
      >
        <DialogHeader>
          <DialogTitle>Export table</DialogTitle>
          <DialogDescription>
            Download a file or copy to the clipboard.
          </DialogDescription>
        </DialogHeader>
        <ul
          aria-label="Export formats"
          className="list-none overflow-hidden rounded-md border divide-y"
        >
          {EXPORT_OPTIONS.filter(
            (option) => option.format !== "geojson" || hasGeometry,
          ).map((option) => {
            const optionLabel = labelForFormat(option.format, hasGeometry);
            const configurableFormat =
              isConfigurable(option.format) ||
              (isGeographic(option.format) && hasGeometry)
                ? option.format
                : null;
            const expanded =
              configurableFormat !== null &&
              expandedFormat === configurableFormat;
            const FormatHeader = configurableFormat ? "button" : "div";
            const panelId = `export-options-${option.format}`;
            const descriptionId = `${panelId}-description`;
            const summaryId = `${panelId}-summary`;
            const rowFailure =
              failure?.action.format === option.format ? failure : null;
            const summary =
              isGeographic(option.format) && hasGeometry
                ? (geometryDisplayName(geometryColumn) ?? "Choose geometry")
                : settingsSummary(settings, option.format);
            const selectedGeometryIndex =
              metadata?.geometry_columns.findIndex(
                (column) => column.name === geometryColumn,
              ) ?? -1;
            const eligibility = isGeographic(option.format)
              ? metadata?.formats[option.format]
              : undefined;
            const blocker =
              isGeographic(option.format) && metadata
                ? geographicBlocker(metadata, option.format, geometryColumn)
                : null;
            const geometryReason = metadataError
              ? `Could not load geometry options: ${metadataError}`
              : (eligibility?.reason ??
                geographicBlockerReason(blocker, optionLabel, geometryColumn));
            const missingPackageFailure =
              rowFailure?.kind === "missing-packages" ? rowFailure : null;
            const missingPackages =
              missingPackageFailure?.packages ??
              (eligibility?.available === false
                ? eligibility.missing_packages
                : []);
            const geographicUnavailable =
              isGeographic(option.format) &&
              ((!!getExportMetadata && !metadata) || blocker !== null);
            const copyUnavailable =
              isGeographic(option.format) &&
              (geographicUnavailable || missingPackages.length > 0);
            return (
              <li
                key={option.format}
                data-testid={`export-row-${option.format}`}
                className={cn(expanded && "bg-muted/40")}
              >
                <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center hover:bg-accent/50">
                  <FormatHeader
                    type={configurableFormat ? "button" : undefined}
                    className={cn(
                      "grid min-h-[60px] min-w-0 grid-cols-[28px_minmax(0,1fr)] items-center gap-x-1 py-2 pl-2.5 pr-1 text-left",
                      configurableFormat &&
                        "cursor-pointer focus-visible:outline-hidden focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring",
                    )}
                    aria-label={
                      configurableFormat ? `${optionLabel} options` : undefined
                    }
                    aria-describedby={
                      configurableFormat
                        ? [descriptionId, summary && summaryId]
                            .filter(Boolean)
                            .join(" ")
                        : undefined
                    }
                    aria-expanded={configurableFormat ? expanded : undefined}
                    aria-controls={configurableFormat ? panelId : undefined}
                    onClick={
                      configurableFormat
                        ? () => toggleExpanded(option.format)
                        : undefined
                    }
                  >
                    <span
                      aria-hidden={true}
                      className="inline-flex h-6 w-6 items-center justify-center"
                    >
                      {configurableFormat && (
                        <ChevronRightIcon
                          className={cn(
                            "h-4 w-4 text-muted-foreground transition-transform",
                            expanded && "rotate-90",
                          )}
                        />
                      )}
                    </span>
                    <span className="flex min-w-0 items-center gap-3 pl-1">
                      <option.icon
                        aria-hidden={true}
                        data-testid={`export-format-icon-${option.format}`}
                        className="h-4 w-4 shrink-0 text-muted-foreground"
                      />
                      <span className="grid min-w-0 gap-1">
                        <span className="flex min-w-0 items-baseline gap-x-2">
                          <span className="text-sm font-medium leading-tight">
                            {optionLabel}
                          </span>
                          {summary && (
                            <span
                              id={summaryId}
                              data-testid={`export-summary-${option.format}`}
                              className="min-w-0 truncate text-xs text-muted-foreground"
                            >
                              {summary}
                            </span>
                          )}
                        </span>
                        <span
                          id={descriptionId}
                          className="text-xs text-muted-foreground leading-tight"
                        >
                          {option.format === "parquet" && hasGeometry
                            ? "Parquet with geometry and CRS metadata"
                            : option.description}
                        </span>
                      </span>
                    </span>
                  </FormatHeader>
                  <div className="flex items-center gap-0.5 pr-2.5">
                    <Tooltip
                      content={
                        option.canDownload
                          ? `Download ${optionLabel}`
                          : `${optionLabel} is available for copy only.`
                      }
                    >
                      <span className="inline-flex">
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          aria-label={`Download ${optionLabel}`}
                          disabled={
                            !option.canDownload ||
                            geographicUnavailable ||
                            missingPackages.length > 0
                          }
                          onClick={
                            option.canDownload &&
                            !geographicUnavailable &&
                            missingPackages.length === 0
                              ? () => {
                                  void handleDownload(option.format);
                                }
                              : undefined
                          }
                        >
                          <DownloadIcon className="h-4 w-4" />
                        </Button>
                      </span>
                    </Tooltip>
                    <Tooltip
                      content={
                        option.canCopy
                          ? `Copy ${optionLabel}`
                          : `${optionLabel} is available for download only.`
                      }
                    >
                      <span className="inline-flex">
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          aria-label={`Copy ${optionLabel}`}
                          disabled={!option.canCopy || copyUnavailable}
                          onClick={
                            option.canCopy && !copyUnavailable
                              ? () => {
                                  void handleCopyAction(option.format);
                                }
                              : undefined
                          }
                        >
                          <ClipboardCopyIcon className="h-4 w-4" />
                        </Button>
                      </span>
                    </Tooltip>
                  </div>
                </div>
                {expanded && configurableFormat && (
                  <fieldset
                    id={panelId}
                    className="grid grid-cols-2 gap-3 border-t bg-muted/50 px-3.5 py-3.5 pl-[52px]"
                  >
                    <legend className="sr-only">{optionLabel} options</legend>
                    {isGeographic(configurableFormat) && (
                      <p className="col-span-2 text-xs text-muted-foreground">
                        {configurableFormat === "geojson"
                          ? "Reproject the selected geometry to longitude and latitude (WGS 84). Keep other geometry columns as complete WKT in their source coordinates."
                          : "Use the selected column as the primary geometry. Preserve all geometry columns and their coordinate reference systems (CRS)."}
                      </p>
                    )}
                    {isGeographic(configurableFormat) ? (
                      <SettingField
                        id="export-primary-geometry"
                        label="Primary geometry"
                        help={`Geometry column to use as the primary geometry in the ${optionLabel} file.`}
                      >
                        <NativeSelect
                          id="export-primary-geometry"
                          className="mb-0 w-full"
                          value={String(selectedGeometryIndex)}
                          onChange={(event) => {
                            const index = Number(event.target.value);
                            setGeometryColumn(
                              metadata?.geometry_columns[index]?.name ?? null,
                            );
                          }}
                        >
                          <option value="-1" disabled={true}>
                            Choose geometry
                          </option>
                          {metadata?.geometry_columns.map((column, index) => (
                            <option key={column.name} value={String(index)}>
                              {column.name || "(unnamed geometry)"}
                            </option>
                          ))}
                        </NativeSelect>
                      </SettingField>
                    ) : (
                      <ExportSettingsFields
                        format={configurableFormat}
                        settings={settings}
                        downloadCsvSeparator={downloadCsvSeparator}
                        onChange={setOverrides}
                      />
                    )}
                  </fieldset>
                )}
                {isGeographic(option.format) &&
                  missingPackages.length === 0 &&
                  geometryReason && (
                    <div className="flex items-center justify-between gap-2 border-t px-3 py-2 pl-[42px] text-xs text-muted-foreground">
                      <span>{geometryReason}</span>
                      {metadataError && (
                        <Button
                          type="button"
                          size="xs"
                          variant="outline"
                          onClick={metadataRequest.refetch}
                        >
                          Retry
                        </Button>
                      )}
                    </div>
                  )}
                {missingPackages.length > 0 && (
                  <div className="border-t px-3 py-2 pl-[42px]">
                    <MissingPackagePrompt
                      packages={missingPackages}
                      featureName={`${optionLabel} export`}
                      description={
                        missingPackageFailure?.description ??
                        eligibility?.reason
                      }
                      onInstall={createInstallRetry(
                        missingPackageFailure?.action ?? {
                          destination: "download",
                          format:
                            option.format === "geojson" ? "geojson" : "parquet",
                        },
                      )}
                      className="items-start"
                    />
                  </div>
                )}
                {rowFailure?.kind === "error" &&
                  missingPackages.length === 0 && (
                    <div className="border-t px-3 py-2 pl-[42px]">
                      <Alert
                        variant="destructive"
                        className="p-3 has-[svg]:pl-9 [&>svg]:left-3 [&>svg]:top-3"
                      >
                        <AlertCircleIcon className="h-4 w-4" />
                        <div>
                          <AlertTitle className="text-sm">
                            {rowFailure.title}
                          </AlertTitle>
                          <AlertDescription className="text-xs">
                            {rowFailure.description}
                          </AlertDescription>
                        </div>
                      </Alert>
                    </div>
                  )}
              </li>
            );
          })}
        </ul>
      </DialogContent>
    </Dialog>
  );
};

interface ExportSettingsFieldsProps {
  format: ConfigurableFormat;
  settings: ExportSettings;
  downloadCsvSeparator?: string | null;
  onChange: React.Dispatch<React.SetStateAction<ExportOverrides>>;
}

const ExportSettingsFields: React.FC<ExportSettingsFieldsProps> = ({
  format,
  settings,
  downloadCsvSeparator,
  onChange,
}) => {
  const id = React.useId();

  const decimalField = (key: "csv" | "tsv") => (
    <SettingField
      id={`${id}-decimal`}
      label="Decimal separator"
      help="Character between the integer and fractional parts of a number."
    >
      <NativeSelect
        id={`${id}-decimal`}
        className="mb-0 w-full"
        value={settings[key].decimalComma ? "comma" : "point"}
        onChange={(event) => {
          const decimalComma = event.target.value === "comma";
          onChange((current) => ({
            ...current,
            [key]: { ...current[key], decimalComma },
          }));
        }}
      >
        <option value="point">Point</option>
        <option value="comma">Comma</option>
      </NativeSelect>
    </SettingField>
  );

  const encodingField = (encoding: Encoding, key: "csv" | "tsv") => (
    <SettingField
      id={`${id}-encoding`}
      label="Encoding"
      help="Text encoding of the saved file. Pick UTF-8 with BOM when Excel shows garbled accents. Copies always use UTF-8."
    >
      <NativeSelect
        id={`${id}-encoding`}
        className="mb-0 w-full"
        value={encoding}
        onChange={(event) => {
          const next = event.target.value as Encoding;
          onChange((current) => ({
            ...current,
            [key]: { ...current[key], encoding: next },
          }));
        }}
      >
        {ENCODINGS.map((item) => (
          <option key={item.value} value={item.value}>
            {item.label}
          </option>
        ))}
      </NativeSelect>
    </SettingField>
  );

  switch (format) {
    case "csv":
      return (
        <>
          <SettingField
            id={`${id}-separator`}
            label="Delimiter"
            help="Character between fields. Semicolon suits spreadsheets in locales that use a comma as the decimal separator."
          >
            <NativeSelect
              id={`${id}-separator`}
              className="mb-0 w-full"
              value={settings.csv.separator}
              onChange={(event) => {
                const next = event.target.value;
                onChange((current) => ({
                  ...current,
                  csv: { ...current.csv, separator: next },
                }));
              }}
            >
              {SEPARATORS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
              {downloadCsvSeparator != null &&
                !SEPARATORS.some(
                  (item) => item.value === downloadCsvSeparator,
                ) && (
                  <option value={downloadCsvSeparator}>
                    {separatorLabel(downloadCsvSeparator)}
                  </option>
                )}
            </NativeSelect>
          </SettingField>
          {encodingField(settings.csv.encoding, "csv")}
          {decimalField("csv")}
          {settings.csv.separator === "," && settings.csv.decimalComma && (
            <p className="col-span-2 text-xs text-muted-foreground">
              Excel in a comma-decimal locale needs the Semicolon delimiter.
            </p>
          )}
        </>
      );
    case "tsv":
      return (
        <>
          {encodingField(settings.tsv.encoding, "tsv")}
          {decimalField("tsv")}
        </>
      );
    case "json":
      return (
        <SettingField
          id={`${id}-ensure-ascii`}
          label="Escape non-ASCII"
          help="Write characters outside ASCII as \\u escapes. Turn off to keep accents and symbols readable in the file."
        >
          <Switch
            id={`${id}-ensure-ascii`}
            size="xs"
            checked={settings.json.ensureAscii}
            onCheckedChange={(checked) => {
              onChange((current) => ({
                ...current,
                json: { ensureAscii: checked },
              }));
            }}
          />
        </SettingField>
      );
    default:
      logNever(format);
      return null;
  }
};

interface SettingFieldProps {
  id: string;
  label: string;
  help: string;
  children: React.ReactNode;
}

const SettingField: React.FC<SettingFieldProps> = ({
  id,
  label,
  help,
  children,
}) => (
  <div className="grid gap-1.5">
    <span className="flex items-center gap-1">
      <Label htmlFor={id} className="text-xs font-medium">
        {label}
      </Label>
      <Tooltip content={help}>
        <button
          type="button"
          className="inline-flex text-muted-foreground hover:text-foreground"
          aria-label={`${label} help`}
        >
          <InfoIcon className="h-3 w-3" />
        </button>
      </Tooltip>
    </span>
    <span className="flex items-center">{children}</span>
  </div>
);

function fetchJson(url: string): Promise<Record<string, unknown>[]> {
  return fetchText(url).then(
    jsonParseWithSpecialChar<Record<string, unknown>[]>,
  );
}

function fetchText(url: string): Promise<string> {
  return fetch(url).then((res) => {
    if (!res.ok) {
      throw new Error(res.statusText);
    }
    return res.text();
  });
}
