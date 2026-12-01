/* Copyright 2026 Marimo. All rights reserved. */

import { useLayoutEffect, useState } from "react";
import type { OutlineItem } from "@/core/cells/outline";
import { OUTLINE_TARGETS } from "@/core/dom/outline";
import { getInitialAppMode } from "@/core/mode";
import { Logger } from "@/utils/Logger";

export interface OutlineEntry {
  item: OutlineItem;
  key: string;
  element: Element | undefined;
}

function outlineTargetKey(id: string | undefined, tag: string, text: string) {
  return id ? `id:${id}` : `${tag}:${text}`;
}

export function resolveOutlineEntries(items: OutlineItem[]): OutlineEntry[] {
  if (items.length === 0) {
    return [];
  }

  const groups = new Map<
    string,
    { entries: OutlineEntry[]; nextOccurrence: number }
  >();
  const entries = items.map((item) => {
    const key = outlineTargetKey(item.id, `h${item.level}`, item.name);
    let group = groups.get(key);
    if (!group) {
      group = { entries: [], nextOccurrence: 0 };
      groups.set(key, group);
    }
    const entry: OutlineEntry = {
      item,
      key: `${key}:${group.entries.length}`,
      element: undefined,
    };
    group.entries.push(entry);
    return entry;
  });

  for (const element of document.querySelectorAll(OUTLINE_TARGETS)) {
    const key = outlineTargetKey(
      element.id,
      element.localName,
      element.id ? "" : (element.textContent ?? ""),
    );
    const group = groups.get(key);
    if (group && group.nextOccurrence < group.entries.length) {
      group.entries[group.nextOccurrence].element = element;
      group.nextOccurrence += 1;
    }
  }

  return entries;
}

const EMPTY_ENTRIES: OutlineEntry[] = [];

export function useActiveOutline(items: OutlineItem[], minItems = 1) {
  const [entries, setEntries] = useState(EMPTY_ENTRIES);
  const [activeKey, setActiveKey] = useState<string>();

  useLayoutEffect(() => {
    if (items.length < minItems) {
      setEntries(EMPTY_ENTRIES);
      setActiveKey(undefined);
      return;
    }

    const resolved = resolveOutlineEntries(items);
    setEntries(resolved);

    const keysByElement = new Map<Element, string>();
    for (const { element, key } of resolved) {
      if (element) {
        keysByElement.set(element, key);
      }
    }
    if (keysByElement.size === 0) {
      return;
    }

    const visible = new Set<Element>();
    const observer = new IntersectionObserver(
      (changes) => {
        for (const { target, isIntersecting } of changes) {
          if (isIntersecting) {
            visible.add(target);
          } else {
            visible.delete(target);
          }
        }

        let topmost: Element | undefined;
        let top = Infinity;
        for (const element of visible) {
          const position = element.getBoundingClientRect().top;
          if (position < top) {
            topmost = element;
            top = position;
          }
        }
        if (topmost) {
          setActiveKey(keysByElement.get(topmost));
        }
      },
      {
        root:
          getInitialAppMode() === "edit"
            ? document.getElementById("App")
            : undefined,
        rootMargin: "0px",
        threshold: 0,
      },
    );
    for (const element of keysByElement.keys()) {
      observer.observe(element);
    }

    return () => observer.disconnect();
  }, [items, minItems]);

  return { entries, activeKey };
}

export function scrollToOutlineEntry({ element, item }: OutlineEntry) {
  if (!element) {
    Logger.warn("Could not find element for outline item", item);
    return;
  }

  element.scrollIntoView({ behavior: "smooth", block: "start" });
  element.classList.add("outline-item-highlight");
  setTimeout(() => {
    element.classList.remove("outline-item-highlight");
  }, 3000);
}
