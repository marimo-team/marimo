/* Copyright 2026 Marimo. All rights reserved. */

import { KnownQueryParams } from "../constants";
import type { NotificationMessageData } from "./messages";

export function removeInternalQueryParams(params: URLSearchParams): void {
  params.delete(KnownQueryParams.accessToken);
  params.delete("refresh_token");
  params.delete(KnownQueryParams.sessionId);
}

export function parseQueryParams(
  search: string | URLSearchParams,
): Record<string, string | string[]> {
  const params = new URLSearchParams(search);
  removeInternalQueryParams(params);
  return Object.fromEntries(
    Array.from(new Set(params.keys()), (key) => {
      const values = params.getAll(key);
      return [key, values.length === 1 ? values[0] : values];
    }),
  );
}

function pushURL(url: URL) {
  if (url.href === window.location.href) {
    return;
  }
  window.history.pushState({}, "", `${url.pathname}${url.search}${url.hash}`);
}

export const queryParamHandlers = {
  append: (data: NotificationMessageData<"query-params-append">) => {
    const url = new URL(window.location.href);
    url.searchParams.append(data.key, data.value);
    pushURL(url);
  },
  set: (data: NotificationMessageData<"query-params-set">) => {
    const url = new URL(window.location.href);
    if (Array.isArray(data.value)) {
      url.searchParams.delete(data.key);
      data.value.forEach((v) => url.searchParams.append(data.key, v));
    } else {
      url.searchParams.set(data.key, data.value);
    }
    pushURL(url);
  },
  delete: (data: NotificationMessageData<"query-params-delete">) => {
    const url = new URL(window.location.href);
    if (data.value == null) {
      url.searchParams.delete(data.key);
    } else {
      url.searchParams.delete(data.key, data.value);
    }
    pushURL(url);
  },
  clear: () => {
    const url = new URL(window.location.href);
    url.search = "";
    pushURL(url);
  },
};
