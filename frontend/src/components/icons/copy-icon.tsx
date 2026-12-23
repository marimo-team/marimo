/* Copyright 2026 Marimo. All rights reserved. */
import { CheckIcon, Copy } from "lucide-react";
import type React from "react";
import { useEffect, useState } from "react";
import { cn } from "@/utils/cn";
import { copyToClipboard } from "@/utils/copy";
import { Events } from "@/utils/events";
import { Logger } from "@/utils/Logger";
import { Tooltip } from "../ui/tooltip";
import { toast } from "../ui/use-toast";

interface Props {
  value: string | ((event: React.MouseEvent) => string | Promise<string>);
  className?: string;
  buttonClassName?: string;
  tooltip?: React.ReactNode | false;
  toastTitle?: string;
  ariaLabel?: string;
}

export const CopyClipboardIcon: React.FC<Props> = ({
  value,
  className,
  buttonClassName,
  tooltip,
  toastTitle,
  ariaLabel,
}) => {
  const [isCopied, setIsCopied] = useState(false);

  useEffect(() => {
    if (!isCopied) {
      return;
    }
    const timeout = setTimeout(() => setIsCopied(false), 2000);
    return () => clearTimeout(timeout);
  }, [isCopied]);

  const handleCopy = Events.stopPropagation(async (event: React.MouseEvent) => {
    const valueToCopy = typeof value === "function" ? value(event) : value;
    try {
      await copyToClipboard(valueToCopy);
    } catch (error) {
      Logger.error("Failed to copy to clipboard", error);
      return;
    }
    setIsCopied(true);
    if (toastTitle) {
      toast({ title: toastTitle });
    }
  });

  const button = (
    <button
      type="button"
      onClick={handleCopy}
      aria-label={ariaLabel ?? "Copy to clipboard"}
      className={buttonClassName}
    >
      {isCopied ? (
        <CheckIcon className={cn(className, "text-(--grass-11)")} />
      ) : (
        <Copy className={className} />
      )}
    </button>
  );

  if (tooltip === false) {
    return button;
  }

  return (
    <Tooltip
      content={isCopied ? "Copied!" : (tooltip ?? "Copy to clipboard")}
      delayDuration={400}
    >
      {button}
    </Tooltip>
  );
};
