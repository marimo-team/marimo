/* Copyright 2026 Marimo. All rights reserved. */

import type {
  ChatAddToolApproveResponseFunction,
  DataUIPart,
  DynamicToolUIPart,
  ToolUIPart,
  UIMessage,
} from "ai";
import { BrainIcon, ExternalLinkIcon, FileTextIcon } from "lucide-react";
import React from "react";
import { renderHTML } from "@/plugins/core/RenderHTML";
import { partition } from "@/utils/arrays";
import { logNever } from "@/utils/assertNever";
import { AgentActivity } from "./agent-activity";
import { AttachmentRenderer, SourceChip } from "./chat-components";
import { ChatMarkdown } from "./chat-markdown";
import { PENDING_TOOL_STATES, type ToolState } from "./tool-call/shared";
import { ToolCallView } from "./tool-call/tool-call-view";
import { getRunningToolLabel } from "./tool-call/tool-labels";
import { getTurnTiming } from "./turn-timing";

type Part = UIMessage["parts"][number];
type ToolPart = ToolUIPart | DynamicToolUIPart;

export const renderUIMessage = ({
  message,
  isLast,
  isActive,
  turnStartedAt,
  addToolApprovalResponse,
}: {
  message: UIMessage;
  isLast: boolean;
  /** Whether the chat is currently streaming/submitting a response. */
  isActive: boolean;
  turnStartedAt?: number | null;
  addToolApprovalResponse?: ChatAddToolApproveResponseFunction;
}): React.ReactNode[] => {
  const running = isActive && isLast;
  const visible = message.parts
    .map((part, index) => ({ part, index }))
    .filter(({ part }) => isVisible(part));
  const [work, rest] = partition(visible, ({ part }) => isActivityPart(part));
  const content: React.ReactNode[] = [];

  if (work.length > 0 || (running && rest.length === 0)) {
    const tools = work.flatMap(({ part }) =>
      isAnyToolPart(part) ? [part] : [],
    );
    const pendingTool = tools.findLast((part) =>
      PENDING_TOOL_STATES.has(toolDisplayState(part)),
    );
    let runningLabel = rest.length > 0 ? "Working" : "Thinking";
    if (running && pendingTool) {
      runningLabel = getRunningToolLabel(
        toolName(pendingTool),
        pendingTool.input,
      );
    }
    const timing =
      running && turnStartedAt != null
        ? { startedAt: turnStartedAt }
        : getTurnTiming(message);
    content.push(
      <AgentActivity
        key="activity"
        running={running}
        runningLabel={runningLabel}
        interrupted={
          !running && (timing?.stopped === true || pendingTool != null)
        }
        defaultOpen={!running && rest.length === 0}
        timing={timing}
        toolCount={tools.length}
        failedCount={
          tools.filter((part) => part.state === "output-error").length
        }
        steps={work.map(({ part, index }) => renderPart(part, index))}
      />,
    );
  }
  for (const { part, index } of rest) {
    content.push(renderPart(part, index));
  }
  return content;

  function renderPart(part: Part, index: number) {
    if (isAnyToolPart(part)) {
      return (
        <ToolCallView
          key={index}
          toolName={toolName(part)}
          result={part.output}
          errorText={part.state === "output-error" ? part.errorText : undefined}
          state={toolDisplayState(part)}
          input={part.input}
          approval={part.approval}
          onApprove={addToolApprovalResponse}
          isActive={running}
          className={part.state === "approval-requested" ? "my-1" : undefined}
        />
      );
    }
    if (isDataPart(part)) {
      return null;
    }

    switch (part.type) {
      case "text":
        // Streamdown strips marimo elements, so render them with our own HTML
        // renderer. Other markdown (incl. mo.md HTML) goes through Streamdown.
        if (part.text.includes("<marimo-")) {
          return (
            <React.Fragment key={index}>
              {renderHTML({ html: part.text })}
            </React.Fragment>
          );
        }
        return (
          <div key={index}>
            <ChatMarkdown content={part.text} />
          </div>
        );
      case "reasoning":
        return (
          <div
            key={index}
            className="flex gap-1.5 py-1.5 text-muted-foreground"
          >
            <BrainIcon
              aria-hidden={true}
              className="-ml-px mt-1 size-3 shrink-0"
            />
            <div className="min-w-0 italic [&_p]:my-1 [&_p:first-child]:mt-0">
              <span className="sr-only">Reasoning: </span>
              <ChatMarkdown content={part.text} />
            </div>
          </div>
        );
      case "file":
        return <AttachmentRenderer attachment={part} key={index} />;
      case "reasoning-file":
        return (
          <AttachmentRenderer
            key={index}
            attachment={{
              type: "file",
              mediaType: part.mediaType,
              url: part.url,
            }}
          />
        );
      case "source-document":
        return (
          <SourceChip
            key={index}
            icon={<FileTextIcon className="h-3 w-3 shrink-0" />}
            title={part.title}
            subtitle={part.filename}
          />
        );
      case "source-url":
        return (
          <SourceChip
            key={index}
            icon={<ExternalLinkIcon className="h-3 w-3 shrink-0" />}
            title={part.title ?? part.url}
            subtitle={part.title ? part.url : undefined}
            href={part.url}
          />
        );
      case "custom":
        return (
          <div key={index} className="text-sm text-muted-foreground">
            {part.kind}
          </div>
        );
      case "step-start":
        return null;
      default:
        logNever(part);
        return null;
    }
  }
};

export function getAnswerText(message: UIMessage): string {
  const visible = message.parts.filter(isVisible);
  const lastActivity = visible.findLastIndex(isActivityPart);
  const textOf = (parts: Part[]) =>
    parts
      .flatMap((part) => (part.type === "text" ? [part.text] : []))
      .join("\n");
  return textOf(visible.slice(lastActivity + 1)) || textOf(visible);
}

function isActivityPart(part: Part): boolean {
  return (
    part.type === "reasoning" ||
    part.type === "reasoning-file" ||
    (isAnyToolPart(part) && part.state !== "approval-requested")
  );
}

function toolDisplayState(part: ToolPart): ToolState {
  // The SDK sends both decisions as approval-responded until the server replies.
  if (part.state === "approval-responded" && !part.approval.approved) {
    return "output-denied";
  }
  return part.state;
}

function isVisible(part: Part): boolean {
  switch (part.type) {
    case "step-start":
      return false;
    case "text":
      return part.text.trim().length > 0;
    case "reasoning":
      // Some models (e.g. OpenAI's o-series) emit empty reasoning parts.
      return part.text.trim().length > 0;
    default:
      return !isDataPart(part);
  }
}

function toolName(part: ToolPart): string {
  return part.type === "dynamic-tool" ? part.toolName : part.type;
}

function isAnyToolPart(part: Part): part is ToolPart {
  return part.type === "dynamic-tool" || part.type.startsWith("tool-");
}

function isDataPart(part: Part): part is DataUIPart<Record<string, unknown>> {
  return part.type.startsWith("data-");
}
