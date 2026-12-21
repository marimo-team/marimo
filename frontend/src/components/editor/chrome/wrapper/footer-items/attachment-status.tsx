/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue } from "jotai";
import { BotIcon, ExternalLinkIcon, Loader2Icon } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ExternalLink } from "@/components/ui/links";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  type Attachment,
  attachmentLabel,
  useNotebookAttachments,
} from "@/core/notebook";
import { agentToast } from "@/components/editor/agent-toast";
import { pairConfigAtom } from "@/core/config/pair";
import { stableSessionIdAtom } from "@/core/kernel/session";
import { API } from "@/core/network/api";
import { useTimeAgo } from "@/hooks/useFormatting";
import { FooterItem } from "../footer-item";

export function AttachmentStatus() {
  const hostEnabled = useAtomValue(pairConfigAtom)?.hostEnabled;
  const agents = useNotebookAttachments("agent");
  const [open, setOpen] = useState(false);
  const previous = useRef(new Set<string>());
  const automatic = useRef(false);
  const pointerInside = useRef(false);
  const timeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const stopTimer = useCallback(() => clearTimeout(timeout.current), []);
  const startTimer = useCallback(() => {
    stopTimer();
    timeout.current = setTimeout(() => setOpen(false), 3000);
  }, [stopTimer]);
  const preserveEditorFocus = (event: Event) => {
    if (automatic.current) {
      event.preventDefault();
    }
  };

  useEffect(() => {
    if (!open) {
      pointerInside.current = false;
    }
    const current = new Set(
      hostEnabled ? agents.map((agent) => agent.identity ?? agent.id) : [],
    );
    const connected = [...current].some((id) => !previous.current.has(id));
    for (const id of current) {
      previous.current.add(id);
    }
    if (current.size === 0) {
      stopTimer();
      setOpen(false);
    } else if (connected) {
      if (open && !automatic.current) {
        return;
      }
      automatic.current = true;
      setOpen(true);
      if (!pointerInside.current) {
        startTimer();
      }
    }
  }, [agents, hostEnabled, open, startTimer, stopTimer]);

  useEffect(() => stopTimer, [stopTimer]);

  if (!hostEnabled || agents.length === 0) {
    return null;
  }
  const identities = new Set(agents.map((agent) => agent.identity ?? agent.id));
  const nameCounts = new Map<string, number>();
  for (const agent of agents) {
    const name = attachmentLabel(agent);
    nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
  }
  const label =
    identities.size === 1
      ? `Paired with ${attachmentLabel(agents[0])}`
      : `Paired with ${identities.size} agents`;

  return (
    <Popover
      open={open}
      onOpenChange={(nextOpen) => {
        automatic.current = false;
        stopTimer();
        setOpen(nextOpen);
      }}
    >
      <PopoverTrigger asChild={true}>
        <FooterItem
          asChild={true}
          className="text-xs"
          tooltip={label}
          selected={open}
          data-testid="footer-attachment-status"
          aria-label={label}
        >
          <button type="button">
            <span className="flex items-center gap-1.5">
              <BotIcon className="w-4 h-4" />
              <span className="max-w-48 truncate">{label}</span>
            </span>
          </button>
        </FooterItem>
      </PopoverTrigger>
      <PopoverContent
        className="w-72 p-1 text-sm"
        side="top"
        align="start"
        onOpenAutoFocus={preserveEditorFocus}
        onCloseAutoFocus={preserveEditorFocus}
        onPointerEnter={() => {
          pointerInside.current = true;
          stopTimer();
        }}
        onPointerLeave={() => {
          pointerInside.current = false;
          if (automatic.current) {
            startTimer();
          }
        }}
        onFocusCapture={() => {
          automatic.current = false;
          stopTimer();
        }}
      >
        <div className="flex items-center justify-between px-2 py-1.5">
          <h4 className="font-semibold">Paired agents</h4>
          <ExternalLink href="https://links.marimo.app/docs-marimo-pair">
            <span className="text-xs font-normal flex items-center gap-1">
              Docs
              <ExternalLinkIcon className="w-3 h-3" />
            </span>
          </ExternalLink>
        </div>
        <div className="-mx-1 my-1 h-px bg-border" />
        <div className="max-h-72 overflow-auto divide-y">
          {agents.map((attachment) => (
            <AttachmentStatusItem
              key={attachment.id}
              attachment={attachment}
              hasDuplicateName={
                (nameCounts.get(attachmentLabel(attachment)) ?? 0) > 1
              }
            />
          ))}
        </div>
      </PopoverContent>
    </Popover>
  );
}

function AttachmentStatusItem({
  attachment,
  hasDuplicateName,
}: {
  attachment: Attachment;
  hasDuplicateName: boolean;
}) {
  const stableSessionId = useAtomValue(stableSessionIdAtom);
  const [state, setState] = useState<"idle" | "confirming" | "disconnecting">(
    "idle",
  );
  const confirming = state !== "idle";
  const disconnecting = state === "disconnecting";
  const disconnectButton = useRef<HTMLButtonElement>(null);
  const timeAgo = useTimeAgo();
  const label = attachmentLabel(attachment);
  const disconnectLabel = disconnecting
    ? `Disconnecting ${label}`
    : confirming
      ? `Confirm disconnect ${label}`
      : `Disconnect ${label}`;

  const disconnect = async () => {
    if (disconnecting || !stableSessionId) {
      return;
    }
    setState("disconnecting");
    try {
      await API.post(
        `/pair/notebooks/${encodeURIComponent(stableSessionId)}/attachments/detach`,
        { attachment_id: attachment.id },
      );
    } catch {
      agentToast({ variant: "danger", title: `Could not disconnect ${label}` });
    } finally {
      setState("idle");
    }
  };

  return (
    <div className="px-2 py-1.5">
      <div className="flex items-center justify-between gap-2">
        <h5 className="min-w-0 truncate font-medium" title={label}>
          {label}
        </h5>
        <div className="flex shrink-0 items-center gap-2">
          {confirming && (
            <Button
              size="xs"
              variant="ghost"
              disabled={disconnecting}
              onClick={() => {
                setState("idle");
                disconnectButton.current?.focus();
              }}
              aria-label={`Cancel disconnect ${label}`}
              title={`Cancel disconnect ${label}`}
            >
              Cancel
            </Button>
          )}
          <Button
            ref={disconnectButton}
            size="xs"
            variant={confirming ? "destructive" : "outline"}
            className="gap-1.5 shadow-none"
            disabled={disconnecting || !stableSessionId}
            onClick={confirming ? disconnect : () => setState("confirming")}
            aria-label={disconnectLabel}
            title={disconnectLabel}
            aria-busy={disconnecting}
          >
            {disconnecting && (
              <Loader2Icon
                className="size-3.5 animate-spin"
                aria-hidden={true}
              />
            )}
            {disconnecting
              ? "Disconnecting…"
              : confirming
                ? "Disconnect?"
                : "Disconnect"}
          </Button>
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        Paired{" "}
        {timeAgo(attachment.created_at).replace(/^(Today|Yesterday)/, (day) =>
          day.toLowerCase(),
        )}
      </p>
      {hasDuplicateName && (
        <p className="text-xs font-mono text-muted-foreground break-all">
          {attachment.id}
        </p>
      )}
    </div>
  );
}
