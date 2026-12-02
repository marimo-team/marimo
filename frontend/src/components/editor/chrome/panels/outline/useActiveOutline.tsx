/* Copyright 2026 Marimo. All rights reserved. */

import { dequal } from "dequal";
import { atom, useAtomValue } from "jotai";
import { selectAtom } from "jotai/utils";
import { useMemo, useSyncExternalStore } from "react";
import { notebookOutline } from "@/core/cells/cells";
import { CellOutputId } from "@/core/cells/ids";
import type { NotebookOutlineItem } from "@/core/cells/outline";
import { OUTLINE_HEADING_TAGS, OUTLINE_TARGETS } from "@/core/dom/outline";
import { getInitialAppMode } from "@/core/mode";
import { Functions } from "@/utils/functions";
import { Logger } from "@/utils/Logger";
import { createSharedSubscription } from "@/utils/shared-resource";

interface OutlineTarget {
  key: string;
  element: Element | undefined;
}

export interface OutlineEntry extends OutlineTarget {
  item: NotebookOutlineItem;
}

const OUTPUT_ROOT = '[data-cell-role="output"]';

// An outline widget may render rich labels inside a cell's own output.
const OUTPUT_TARGETS = `${OUTPUT_ROOT} ${OUTLINE_TARGETS}:not([data-outline-list] *)`;

function outlineTargetKey(
  outputId: string,
  id: string | undefined,
  tag: string,
  text: string,
) {
  return JSON.stringify([outputId, id ? `id:${id}` : `${tag}:${text}`]);
}

export function outlineLocators(items: NotebookOutlineItem[]) {
  const occurrences = new Map<string, number>();
  return items.map((item) => {
    const group = outlineTargetKey(
      CellOutputId.create(item.cellId),
      item.id,
      `h${item.level}`,
      item.name,
    );
    const occurrence = occurrences.get(group) ?? 0;
    occurrences.set(group, occurrence + 1);
    return { group, key: `${group}:${occurrence}` };
  });
}

type OutlineLocators = ReturnType<typeof outlineLocators>;

function elementTargetKey(element: Element) {
  if (element.id || OUTLINE_HEADING_TAGS.has(element.localName)) {
    const output = element.parentElement?.closest(OUTPUT_ROOT);
    if (output) {
      return outlineTargetKey(
        output.id,
        element.id,
        element.localName,
        element.id ? "" : (element.textContent ?? ""),
      );
    }
  }
}

export function resolveOutlineTargets(
  locators: OutlineLocators,
): OutlineTarget[] {
  const groups = new Map<
    string,
    { targets: OutlineTarget[]; nextOccurrence: number }
  >();
  const targets = locators.map(({ group: targetGroup, key }) => {
    let group = groups.get(targetGroup);
    if (!group) {
      group = { targets: [], nextOccurrence: 0 };
      groups.set(targetGroup, group);
    }
    const target: OutlineTarget = {
      key,
      element: undefined,
    };
    group.targets.push(target);
    return target;
  });

  for (const element of document.querySelectorAll(OUTPUT_TARGETS)) {
    const key = elementTargetKey(element);
    const group = key === undefined ? undefined : groups.get(key);
    if (group && group.nextOccurrence < group.targets.length) {
      group.targets[group.nextOccurrence].element = element;
      group.nextOccurrence += 1;
    }
  }

  return targets;
}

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

function observeOutlineTargets(
  locators: OutlineLocators,
  onTargets: (targets: OutlineTarget[]) => void,
) {
  const requestedKeys = new Set(locators.map(({ group }) => group));
  const targetKeys = new Map<Element, string>();
  const refresh = () => {
    const targets = resolveOutlineTargets(locators);
    targetKeys.clear();
    for (const [index, { element }] of targets.entries()) {
      if (element) {
        targetKeys.set(element, locators[index].group);
      }
    }
    onTargets(targets);
  };

  const requestedTargetKey = (element: Element) => {
    const key = elementTargetKey(element);
    if (
      key !== undefined &&
      requestedKeys.has(key) &&
      element.isConnected &&
      element.matches(OUTPUT_TARGETS)
    ) {
      return key;
    }
  };

  const hasChangedKey = (element: Element) =>
    targetKeys.get(element) !== requestedTargetKey(element);

  const affectsTargets = ({
    target,
    type,
    attributeName,
    addedNodes,
    removedNodes,
  }: MutationRecord) => {
    if (type === "attributes") {
      if (!(target instanceof Element)) {
        return false;
      }
      if (attributeName === "data-cell-role" || target.matches(OUTPUT_ROOT)) {
        return subtreeContainsTarget(target, hasChangedKey);
      }
      return hasChangedKey(target);
    }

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
        subtreeContainsTarget(
          node,
          (element) => requestedTargetKey(element) !== undefined,
        ),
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
    attributeFilter: ["id", "data-cell-role"],
  });
  return () => observer.disconnect();
}

function observeActiveHeading(
  elements: Iterable<Element>,
  onActiveHeading: (element: Element) => void,
) {
  const visible = new Set<Element>();
  let isObserving = true;
  const observer = new IntersectionObserver(
    (changes) => {
      if (!isObserving) {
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
        onActiveHeading(topmost);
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
  for (const element of elements) {
    observer.observe(element);
  }

  return () => {
    isObserving = false;
    observer.disconnect();
  };
}

interface OutlineSnapshot {
  targets: OutlineTarget[];
  activeKey: string | undefined;
}

const EMPTY_OUTLINE: OutlineSnapshot = { targets: [], activeKey: undefined };

function createOutlineTracker(locators: OutlineLocators) {
  let snapshot = EMPTY_OUTLINE;
  const subscribe = createSharedSubscription((notify) => {
    let activeHeading: Element | undefined;
    let stopTrackingActive: (() => void) | undefined;
    const stopTrackingTargets = observeOutlineTargets(locators, (targets) => {
      if (
        targets.length === snapshot.targets.length &&
        targets.every(
          (target, i) => target.element === snapshot.targets[i].element,
        )
      ) {
        return;
      }
      stopTrackingActive?.();

      const keysByElement = new Map<Element, string>();
      for (const { element, key } of targets) {
        if (element) {
          keysByElement.set(element, key);
        }
      }
      const activeKey = activeHeading && keysByElement.get(activeHeading);
      if (activeKey === undefined) {
        activeHeading = undefined;
      }
      snapshot = { targets, activeKey };
      notify();

      stopTrackingActive =
        keysByElement.size === 0
          ? undefined
          : observeActiveHeading(keysByElement.keys(), (element) => {
              const activeKey = keysByElement.get(element);
              if (activeKey !== undefined && activeKey !== snapshot.activeKey) {
                activeHeading = element;
                snapshot = { targets, activeKey };
                notify();
              }
            });
    });

    return () => {
      stopTrackingTargets();
      stopTrackingActive?.();
      snapshot = EMPTY_OUTLINE;
    };
  });

  return { locators, subscribe, getSnapshot: () => snapshot };
}

const emptySnapshot = () => EMPTY_OUTLINE;
const inactiveTracker = {
  subscribe: () => Functions.NOOP,
  getSnapshot: emptySnapshot,
};

const outlineLocatorsAtom = selectAtom(
  notebookOutline,
  ({ items }) => outlineLocators(items),
  dequal,
);
const outlineTrackerAtom = atom((get) =>
  createOutlineTracker(get(outlineLocatorsAtom)),
);

export function useActiveOutline(minItems = 1) {
  const { items } = useAtomValue(notebookOutline);
  const tracker = useAtomValue(outlineTrackerAtom);
  const { locators } = tracker;
  const { subscribe, getSnapshot } =
    locators.length < minItems ? inactiveTracker : tracker;
  const outline = useSyncExternalStore(subscribe, getSnapshot, emptySnapshot);

  const entries = useMemo(() => {
    if (locators.length < minItems) {
      return [];
    }
    return locators.map(({ key }, index) => {
      const target = outline.targets[index];
      return {
        key,
        item: items[index],
        element: target?.key === key ? target.element : undefined,
      };
    });
  }, [items, locators, minItems, outline.targets]);
  return { entries, activeKey: outline.activeKey };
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
