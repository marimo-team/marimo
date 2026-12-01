/* Copyright 2026 Marimo. All rights reserved. */

import { useLayoutEffect, useState } from "react";
import type { OutlineItem } from "@/core/cells/outline";
import { OUTLINE_HEADING_TAGS, OUTLINE_TARGETS } from "@/core/dom/outline";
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

function itemTargetKey(item: OutlineItem) {
  return outlineTargetKey(item.id, `h${item.level}`, item.name);
}

function elementTargetKey(element: Element) {
  if (element.id || OUTLINE_HEADING_TAGS.has(element.localName)) {
    return outlineTargetKey(
      element.id,
      element.localName,
      element.id ? "" : (element.textContent ?? ""),
    );
  }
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
    const key = itemTargetKey(item);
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
    const key = elementTargetKey(element);
    const group = key === undefined ? undefined : groups.get(key);
    if (group && group.nextOccurrence < group.entries.length) {
      group.entries[group.nextOccurrence].element = element;
      group.nextOccurrence += 1;
    }
  }

  return entries;
}

const EMPTY_ENTRIES: OutlineEntry[] = [];

function subtreeContainsTarget(
  node: Node,
  isTarget: (element: Element) => boolean,
) {
  if (!(node instanceof Element)) {
    return false;
  }
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_ELEMENT);
  for (let element: Node | null = node; element; element = walker.nextNode()) {
    if (element instanceof Element && isTarget(element)) {
      return true;
    }
  }
  return false;
}

function observeOutlineEntries(
  items: OutlineItem[],
  onEntries: (entries: OutlineEntry[]) => void,
) {
  const requestedKeys = new Set(items.map(itemTargetKey));
  const targetKeys = new Map<Element, string>();
  const refresh = () => {
    const entries = resolveOutlineEntries(items);
    targetKeys.clear();
    for (const { element, item } of entries) {
      if (element) {
        targetKeys.set(element, itemTargetKey(item));
      }
    }
    onEntries(entries);
  };

  const isRequestedTarget = (
    element: Element,
    key = elementTargetKey(element),
  ) =>
    key !== undefined &&
    requestedKeys.has(key) &&
    element.isConnected &&
    element.matches(OUTLINE_TARGETS);

  const hasChangedKey = (element: Element) => {
    const previous = targetKeys.get(element);
    const next = elementTargetKey(element);
    return (
      previous !== next &&
      (previous !== undefined || isRequestedTarget(element, next))
    );
  };

  const affectsTargets = ({
    target,
    type,
    addedNodes,
    removedNodes,
  }: MutationRecord) => {
    if (type === "attributes") {
      return target instanceof Element && hasChangedKey(target);
    }

    // Inline text edits can change the key of an ID-less heading.
    for (
      let element = target instanceof Element ? target : target.parentElement;
      element;
      element = element.parentElement
    ) {
      if (
        !element.id &&
        OUTLINE_HEADING_TAGS.has(element.localName) &&
        hasChangedKey(element)
      ) {
        return true;
      }
    }

    return (
      [...removedNodes].some((node) =>
        subtreeContainsTarget(node, (element) => targetKeys.has(element)),
      ) ||
      [...addedNodes].some((node) =>
        subtreeContainsTarget(node, isRequestedTarget),
      )
    );
  };

  refresh();
  const observer = new MutationObserver((changes) => {
    if (changes.some(affectsTargets)) {
      refresh();
    }
  });
  observer.observe(document, {
    subtree: true,
    childList: true,
    characterData: true,
    attributeFilter: ["id"],
  });
  return () => observer.disconnect();
}

export function useActiveOutline(items: OutlineItem[], minItems = 1) {
  const [entries, setEntries] = useState(EMPTY_ENTRIES);
  const [activeKey, setActiveKey] = useState<string>();

  useLayoutEffect(() => {
    if (items.length < minItems) {
      setEntries(EMPTY_ENTRIES);
      setActiveKey(undefined);
      return;
    }

    return observeOutlineEntries(items, setEntries);
  }, [items, minItems]);

  useLayoutEffect(() => {
    const keysByElement = new Map<Element, string>();
    for (const { element, key } of entries) {
      if (element) {
        keysByElement.set(element, key);
      }
    }
    setActiveKey((key) =>
      entries.some((entry) => entry.key === key && entry.element)
        ? key
        : undefined,
    );
    if (keysByElement.size === 0) {
      return;
    }

    let observing = true;
    const visible = new Set<Element>();
    const observer = new IntersectionObserver(
      (changes) => {
        if (!observing) {
          return;
        }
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
          if (!element.isConnected) {
            continue;
          }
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

    return () => {
      observing = false;
      observer.disconnect();
    };
  }, [entries]);

  return { entries, activeKey };
}

export function scrollToOutlineEntry({ element, item }: OutlineEntry) {
  if (!element?.isConnected) {
    Logger.warn("Could not find element for outline item", item);
    return;
  }

  element.scrollIntoView({ behavior: "smooth", block: "start" });
  element.classList.add("outline-item-highlight");
  setTimeout(() => {
    element.classList.remove("outline-item-highlight");
  }, 3000);
}
