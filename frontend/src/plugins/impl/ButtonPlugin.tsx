/* Copyright 2026 Marimo. All rights reserved. */

import { type DOMNode, Element } from "html-react-parser";
import type { JSX } from "react";
import { z } from "zod";
import { KeyboardHotkeys } from "@/components/shortcuts/renderShortcut";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/utils/cn";
import { Button } from "../../components/ui/button";
import { renderHTML } from "../core/RenderHTML";
import type { IPlugin, IPluginProps } from "../types";
import { type Intent, zodIntent } from "./common/intent";

interface Data {
  label: string;
  kind: Intent;
  disabled: boolean;
  fullWidth: boolean;
  tooltip?: string;
  keyboardShortcut?: string;
}

// A disabled button does not disable interactive descendants in an HTML label.
function disableLabelControls(node: DOMNode) {
  if (!(node instanceof Element)) {
    return;
  }
  delete node.attribs.tabindex;
  if (node.name === "a") {
    delete node.attribs.href;
    delete node.attribs["xlink:href"];
  } else if (["button", "input", "select", "textarea"].includes(node.name)) {
    node.attribs.disabled = "";
  }
}

// Clicks inside disabled buttons can stop before React's delegated handlers.
function blockLabelClicks(label: HTMLSpanElement | null) {
  if (label) {
    label.onclick = (evt) => {
      evt.preventDefault();
      evt.stopPropagation();
    };
  }
}

export class ButtonPlugin implements IPlugin<number, Data> {
  public tagName = "marimo-button";

  public validator = z.object({
    label: z.string(),
    kind: zodIntent,
    disabled: z.boolean().default(false),
    fullWidth: z.boolean().default(false),
    tooltip: z.string().optional(),
    keyboardShortcut: z.string().optional(),
  });

  public render(props: IPluginProps<number, Data>): JSX.Element {
    const {
      data: { disabled, kind, label, fullWidth, tooltip, keyboardShortcut },
    } = props;
    const tooltipContent =
      keyboardShortcut && !tooltip ? (
        <KeyboardHotkeys shortcut={keyboardShortcut} />
      ) : (
        tooltip
      );

    const content = renderHTML({
      html: label,
      additionalReplacements: disabled ? [disableLabelControls] : undefined,
    });

    // value counts number of times button was clicked
    const button = (
      <Button
        data-testid="marimo-plugin-button"
        variant={kindToButtonVariant(kind)}
        disabled={disabled}
        size="xs"
        keyboardShortcut={keyboardShortcut}
        className={cn({
          "w-full": fullWidth,
          "w-fit": !fullWidth,
          "[&_[data-tooltip]]:pointer-events-auto": disabled,
          "disabled:pointer-events-auto": disabled && tooltipContent,
        })}
        onClick={(evt) => {
          if (disabled) {
            return;
          }
          evt.stopPropagation();
          props.setValue((v) => v + 1);
        }}
        type="submit"
      >
        {disabled ? (
          <span className="contents" ref={blockLabelClicks}>
            {content}
          </span>
        ) : (
          content
        )}
      </Button>
    );

    if (tooltipContent) {
      return (
        <Tooltip content={tooltipContent} delayDuration={200}>
          {button}
        </Tooltip>
      );
    }

    return button;
  }
}

function kindToButtonVariant(kind: Intent) {
  switch (kind) {
    case "neutral":
      return "secondary";
    case "danger":
      return "destructive";
    case "warn":
      return "warn";
    case "success":
      return "success";
  }
}
