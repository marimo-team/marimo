/* Copyright 2026 Marimo. All rights reserved. */

import { usePrevious } from "@dnd-kit/utilities";
import { useAtomValue } from "jotai";
import { useEffect, useRef } from "react";
import { cellErrorCount } from "@/core/cells/cells";
import { useEventListener } from "@/hooks/useEventListener";
import successFaviconUrl from "../../assets/circle-check.ico";
import runningFaviconUrl from "../../assets/circle-play.ico";
import errorFaviconUrl from "../../assets/circle-x.ico";

const FAVICON_PATHS = {
  idle: "./favicon.ico",
  success: successFaviconUrl,
  running: runningFaviconUrl,
  error: errorFaviconUrl,
} as const;

function getOrCreateFavicon(): HTMLLinkElement {
  const existingFavicon =
    document.querySelector<HTMLLinkElement>("link[rel~='icon']");
  if (existingFavicon) {
    return existingFavicon;
  }

  const favicon = document.createElement("link");
  favicon.rel = "icon";
  document.head.append(favicon);
  return favicon;
}

interface Props {
  isRunning: boolean;
}

function maybeSendNotification(numErrors: number) {
  if (document.visibilityState === "visible") {
    return;
  }

  const sendNotification = () => {
    if (numErrors === 0) {
      new Notification("Execution completed", {
        body: "Your notebook run completed successfully.",
        icon: FAVICON_PATHS.success,
      });
    } else {
      new Notification("Execution failed", {
        body: `Your notebook run encountered ${numErrors} error(s).`,
        icon: FAVICON_PATHS.error,
      });
    }
  };

  if (!("Notification" in window) || Notification.permission === "denied") {
    // Return
  } else if (Notification.permission === "granted") {
    sendNotification();
  } else if (Notification.permission === "default") {
    // We need to ask the user for permission
    Notification.requestPermission().then((permission) => {
      // If the user accepts, let's create a notification
      if (permission === "granted") {
        sendNotification();
      }
    });
  }
}

export const DynamicFavicon = (props: Props) => {
  const { isRunning } = props;
  const numErrors = useAtomValue(cellErrorCount);
  const idleHrefRef = useRef<string | null>(null);

  const getIdleHref = (favicon: HTMLLinkElement): string => {
    if (idleHrefRef.current === null) {
      idleHrefRef.current = favicon.getAttribute("href") || FAVICON_PATHS.idle;
    }
    return idleHrefRef.current;
  };

  useEffect(() => {
    const favicon = getOrCreateFavicon();
    const idleHref = getIdleHref(favicon);

    // No change on startup (autorun enabled or not)
    // Treat the page's initial favicon (or default marimo favicon) as "idle"
    if (
      !isRunning &&
      (favicon.getAttribute("href") || FAVICON_PATHS.idle) === idleHref
    ) {
      return;
    }

    const key = isRunning ? "running" : numErrors === 0 ? "success" : "error";
    favicon.href = FAVICON_PATHS[key];

    if (!document.hasFocus()) {
      // The focus listener resets the favicon when the user returns.
      return;
    }

    const timeoutId = setTimeout(() => {
      favicon.href = idleHref;
    }, 3000);
    return () => clearTimeout(timeoutId);
  }, [isRunning, numErrors]);

  // Send user notification when run has completed
  const prevRunning = usePrevious(isRunning) ?? isRunning;
  useEffect(() => {
    if (prevRunning && !isRunning) {
      maybeSendNotification(numErrors);
    }
  }, [numErrors, prevRunning, isRunning]);

  // When notebook comes back in focus, reset favicon
  useEventListener(window, "focus", () => {
    if (!isRunning) {
      const favicon = getOrCreateFavicon();
      favicon.href = getIdleHref(favicon);
    }
  });

  return null;
};
