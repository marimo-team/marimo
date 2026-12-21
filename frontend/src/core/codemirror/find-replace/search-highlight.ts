/* Copyright 2026 Marimo. All rights reserved. */
import { SearchQuery } from "@codemirror/search";
import { RangeSetBuilder, StateEffect, StateField } from "@codemirror/state";
import {
  Decoration,
  type DecorationSet,
  EditorView,
  ViewPlugin,
  type ViewUpdate,
} from "@codemirror/view";
import { atomWithSelectedInputs } from "@/core/state/atom-with-selected-inputs";
import { store } from "@/core/state/jotai";
import { createSharedIntersectionObserver } from "@/utils/shared-intersection-observer";
import { createSharedSubscription } from "@/utils/shared-resource";
import { asQueryCreator, type QueryType } from "./query";
import { findReplaceAtom } from "./state";

const emptyQuery = asQueryCreator(new SearchQuery({ search: "" })).create();

const highlightQueryAtom = atomWithSelectedInputs(
  findReplaceAtom,
  ({ isOpen, findText, caseSensitive, regexp, wholeWord }) =>
    [isOpen ? findText : "", caseSensitive, regexp, wholeWord] as const,
  ([search, caseSensitive, regexp, wholeWord]) =>
    search
      ? asQueryCreator(
          new SearchQuery({ search, caseSensitive, regexp, wholeWord }),
        ).create()
      : emptyQuery,
);

// A zero-area intersection can still touch the viewport edge.
const observeViewport = createSharedIntersectionObserver(
  { threshold: Number.EPSILON },
  (entry) => entry.intersectionRatio > 0,
);
const subscribeToQuery = createSharedSubscription((notify) =>
  store.sub(highlightQueryAtom, notify),
);
const setSearchQuery = StateEffect.define<QueryType>();

export const searchState = StateField.define<QueryType>({
  create: () => store.get(highlightQueryAtom),
  update(value, tr) {
    for (const effect of tr.effects) {
      if (effect.is(setSearchQuery)) {
        value = effect.value;
      }
    }
    return value;
  },
});

const matchMark = Decoration.mark({
  class: "cm-searchMatch",
});
const selectedMatchMark = Decoration.mark({
  class: "cm-searchMatch cm-searchMatch-selected",
});

const HighlightMargin = 250;

// Adapted from from https://github.com/codemirror/search/blob/e766a897aef7515f7ded46ee60b60b875241239e/src/search.ts

export const searchHighlighter = ViewPlugin.fromClass(
  class {
    public decorations: DecorationSet;
    public readonly view: EditorView;
    private readonly unobserve: () => void;
    private unsubscribe?: () => void;

    public constructor(view: EditorView) {
      this.view = view;
      this.decorations = this.highlight(view.state.field(searchState));

      const syncQuery = () => {
        const query = store.get(highlightQueryAtom);
        if (!view.state.readOnly && query !== view.state.field(searchState)) {
          view.dispatch({ effects: setSearchQuery.of(query) });
        }
      };

      this.unobserve = observeViewport(view.dom, (isVisible) => {
        if (isVisible) {
          this.unsubscribe ??= subscribeToQuery(syncQuery);
          syncQuery();
        } else {
          this.unsubscribe?.();
          this.unsubscribe = undefined;
        }
      });
    }

    public destroy() {
      this.unobserve();
      this.unsubscribe?.();
    }

    public update(update: ViewUpdate) {
      const state = update.state.field(searchState);
      if (
        state !== update.startState.field(searchState) ||
        update.docChanged ||
        update.selectionSet ||
        update.viewportChanged
      ) {
        this.decorations = this.highlight(state);
      }
    }

    public highlight(query: QueryType) {
      if (!query.spec.valid) {
        return Decoration.none;
      }
      const { view } = this;
      const builder = new RangeSetBuilder<Decoration>();
      const ranges = view.visibleRanges;
      const l = ranges.length;
      for (let i = 0; i < l; i++) {
        let { to } = ranges[i];
        const { from } = ranges[i];
        while (i < l - 1 && to > ranges[i + 1].from - 2 * HighlightMargin) {
          to = ranges[++i].to;
        }
        query.highlight(view.state, from, to, (from, to) => {
          const selected = view.state.selection.ranges.some(
            (r) => r.from === from && r.to === to,
          );
          builder.add(from, to, selected ? selectedMatchMark : matchMark);
        });
      }
      return builder.finish();
    }
  },
  {
    decorations: (v) => v.decorations,
  },
);

export const highlightTheme = EditorView.baseTheme({
  "&light .cm-searchMatch": {
    backgroundColor: "var(--cm-search-match-background-light)",
  },
  "&dark .cm-searchMatch": {
    backgroundColor: "var(--cm-search-match-background-dark)",
  },

  "&light .cm-searchMatch-selected": { backgroundColor: "transparent" },
  "&dark .cm-searchMatch.cm-searchMatch-selected": {
    backgroundColor:
      "var(--cm-search-match-selected-background-dark) !important",
  },
});
