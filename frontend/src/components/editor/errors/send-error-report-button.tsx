/* Copyright 2026 Marimo. All rights reserved. */

import type { JsonValue } from "@marimo-team/client/protocol";
import { useAtomValue } from "jotai";
import { ChevronDownIcon, SendIcon } from "lucide-react";
import { useState } from "react";
import { agentToast } from "@/components/editor/agent-toast";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { pairConfigAtom } from "@/core/config/pair";
import { attachmentLabel, useNotebookAttachments } from "@/core/notebook";
import {
  activeNotebookAtom,
  activeNotebookBackendAtom,
} from "@/core/session/active-notebook";
import { uniqueBy } from "@/utils/arrays";
import { prettyError } from "@/utils/errors";

const MAX_MESSAGE_BYTES = 65_536;

export function SendErrorReportButton({
  getContent,
}: {
  getContent: () => unknown;
}) {
  const hostEnabled = useAtomValue(pairConfigAtom)?.hostEnabled;
  const attachments = useNotebookAttachments("agent");
  const notebook = useAtomValue(activeNotebookAtom);
  const backend = useAtomValue(activeNotebookBackendAtom);
  const [sending, setSending] = useState(false);
  const agents = uniqueBy(
    attachments.flatMap((attachment) =>
      attachment.identity
        ? [{ id: attachment.identity, name: attachmentLabel(attachment) }]
        : [],
    ),
    (agent) => agent.id,
  );

  if (
    !hostEnabled ||
    !notebook?.operations.includes("notebook.emit") ||
    !backend ||
    agents.length === 0
  ) {
    return null;
  }

  const send = async (to: string | null) => {
    if (sending) {
      return;
    }
    setSending(true);
    try {
      const encoded = JSON.stringify(getContent());
      if (encoded === undefined) {
        throw new Error("The report must be a JSON value.");
      }
      if (new TextEncoder().encode(encoded).byteLength > MAX_MESSAGE_BYTES) {
        throw new Error("The report exceeds 65,536 bytes as JSON.");
      }
      const result = await backend.notebook(notebook.id).emit({
        type: "marimo.agents.message.v1",
        data: {
          message: JSON.parse(encoded) as JsonValue,
          to,
          sender: "marimo error report",
        },
      });
      if (!result.ok) {
        throw new Error(result.problem.detail ?? result.problem.title);
      }
      agentToast({ title: "Sent" });
    } catch (error) {
      agentToast({
        variant: "danger",
        title: "Could not send error",
        description: prettyError(error),
      });
    } finally {
      setSending(false);
    }
  };

  const label = (
    <>
      <SendIcon className="h-3 w-3 mr-2" />
      Send error to agent
    </>
  );
  if (agents.length === 1) {
    return (
      <Button
        size="xs"
        variant="outline"
        disabled={sending}
        onClick={() => send(agents[0].id)}
      >
        {label}
      </Button>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild={true}>
        <Button size="xs" variant="outline" disabled={sending}>
          {label}
          <ChevronDownIcon className="h-3 w-3 ml-2" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {agents.map(({ id, name }) => (
          <DropdownMenuItem key={id} onSelect={() => send(id)}>
            {agents.some((other) => other.id !== id && other.name === name)
              ? `${name} (${id.slice(-6)})`
              : name}
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => send(null)}>
          Send to all agents
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
