/* Copyright 2026 Marimo. All rights reserved. */

import {
  BookOpenIcon,
  BugIcon,
  DatabaseIcon,
  FileSearchIcon,
  ListChecksIcon,
  type LucideIcon,
  NetworkIcon,
  NotebookIcon,
  PencilIcon,
  PlusIcon,
  ScanSearchIcon,
  SquareTerminalIcon,
  Trash2Icon,
  VariableIcon,
  WrenchIcon,
} from "lucide-react";
import { formatToolName } from "./shared";

interface ToolDescription {
  label: string;
  detail?: string;
  icon: LucideIcon;
}

type Phase = "running" | "done";

interface ToolLabels {
  running: string;
  done: string;
  icon: LucideIcon;
}

const KNOWN_TOOLS: Record<string, ToolLabels> = {
  execute_code: {
    running: "Running code",
    done: "Ran code",
    icon: SquareTerminalIcon,
  },
  edit_notebook_tool: {
    running: "Editing notebook",
    done: "Edited notebook",
    icon: PencilIcon,
  },
  get_marimo_rules: {
    running: "Reading marimo guidelines",
    done: "Read marimo guidelines",
    icon: BookOpenIcon,
  },
  get_active_notebooks: {
    running: "Listing notebooks",
    done: "Listed notebooks",
    icon: NotebookIcon,
  },
  get_lightweight_cell_map: {
    running: "Reading notebook",
    done: "Read notebook",
    icon: FileSearchIcon,
  },
  get_cell_runtime_data: {
    running: "Inspecting cells",
    done: "Inspected cells",
    icon: ScanSearchIcon,
  },
  get_cell_outputs: {
    running: "Reading cell outputs",
    done: "Read cell outputs",
    icon: ScanSearchIcon,
  },
  get_tables_and_variables: {
    running: "Reading variables",
    done: "Read variables",
    icon: VariableIcon,
  },
  get_database_tables: {
    running: "Reading database tables",
    done: "Read database tables",
    icon: DatabaseIcon,
  },
  get_notebook_errors: {
    running: "Checking for errors",
    done: "Checked for errors",
    icon: BugIcon,
  },
  lint_notebook: {
    running: "Linting notebook",
    done: "Linted notebook",
    icon: ListChecksIcon,
  },
  get_cell_dependency_graph: {
    running: "Reading dependency graph",
    done: "Read dependency graph",
    icon: NetworkIcon,
  },
};

const EDIT_LABELS: Record<string, ToolLabels> = {
  add_cell: { running: "Adding cell", done: "Added cell", icon: PlusIcon },
  update_cell: {
    running: "Editing cell",
    done: "Edited cell",
    icon: PencilIcon,
  },
  delete_cell: {
    running: "Deleting cell",
    done: "Deleted cell",
    icon: Trash2Icon,
  },
};

export function describeToolCall(
  toolName: string,
  input: unknown,
  phase: Phase,
): ToolDescription {
  const name = formatToolName(toolName);
  const labels = getToolLabels(name, input);
  if (!labels) {
    return {
      label: phase === "running" ? "Calling" : "Called",
      detail: name,
      icon: WrenchIcon,
    };
  }

  const description: ToolDescription = {
    label: labels[phase],
    icon: labels.icon,
  };
  if (labels.code != null) {
    description.detail = summarizeCode(labels.code);
  }
  return description;
}

export function getRunningToolLabel(toolName: string, input: unknown): string {
  const name = formatToolName(toolName);
  return getToolLabels(name, input)?.running ?? `Calling ${name}`;
}

function getToolLabels(
  name: string,
  input: unknown,
): (ToolLabels & { code?: unknown }) | undefined {
  if (!Object.hasOwn(KNOWN_TOOLS, name)) {
    return undefined;
  }
  const labels = KNOWN_TOOLS[name];
  if (name === "execute_code" && isRecord(input)) {
    return { ...labels, code: input.code };
  }
  if (
    name === "edit_notebook_tool" &&
    isRecord(input) &&
    isRecord(input.edit)
  ) {
    const { type, code } = input.edit;
    if (typeof type === "string" && Object.hasOwn(EDIT_LABELS, type)) {
      return { ...EDIT_LABELS[type], code };
    }
  }
  return labels;
}

function summarizeCode(code: unknown): string | undefined {
  if (typeof code !== "string") {
    return undefined;
  }
  const lines = code
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
  return lines.find((line) => !/^(import\s|from\s|#)/.test(line)) ?? lines[0];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
