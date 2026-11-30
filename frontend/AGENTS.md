# Frontend Guidelines

## Code

- Use typed TypeScript functions. Prefer composition over classes or inheritance.
- Extract repeated logic into shared functions, hooks, or components.
- Use type guards and error handling instead of type assertions.
- Use `logNever` or `assertNever` for exhaustive switch cases.
- Keep comments short. Explain reasons that the code does not express.
- Name directories with lowercase dashes (`components/auth-wizard/`) and components with PascalCase (`DashboardMenu.tsx`).
- Use descriptive variables, including boolean prefixes (`isLoading`, `hasError`, `canSubmit`).

## Tests

Place unit tests beside the source or in `__tests__`. Use descriptive names, `describe` groups, and complete assertions. Cover edge cases.

```bash
pnpm turbo --filter @marimo-team/frontend test                            # All tests
pnpm turbo --filter @marimo-team/frontend test src/__tests__/lru.test.ts  # Specific file
```

For Playwright tests, see [e2e-tests/README.md](e2e-tests/README.md).

- Assert work counts rather than timing thresholds: listeners, dispatches, layout reads, derivations, notifications, and publications.
- Cover unchanged inputs, changed inputs, repeated mounts, cleanup, and queued work after disposal.
- Exercise small and large cell counts with individual and aggregate consumers.
- Compare mounted views against pure selectors across stream events. Cover atom-cache release and recreation.

## Shared state and lifetimes

- Define keyed hooks at module scope. Use `createKeyedAtomHook` for atom families or factories, and `createKeyedSelectorHook` for cheap selections.
- Use `atomWithSelectedInputs` (`src/core/state/atom-with-selected-inputs.ts`) before expensive derivations. Select primitives or shared immutable references. Keep selectors cheap: they run on source updates.
- When a cell leaves, release all its atom-family entries.
- For shared DOM subscriptions, use `createSharedSubscription` (`src/utils/shared-resource.ts`). For resources without notifications, use `createSharedResource`. Define both at module scope. Release each acquisition on unmount or plugin destruction.
- For replica stream queues, use `createFrameBatch` with the connection's `AbortSignal`. Flush before confirmed-state reads and protocol barriers. Clear invalid work. After a flush, check the lifetime again: observers can disconnect.
- For debounced CodeMirror analysis, use `createDebouncedEditorUpdate` (`src/core/codemirror/debounced-editor-update.ts`). Read current state in its compute callback. Compare positions and metadata, not only array lengths. For unchanged results, return `undefined`. Call `destroy()` during plugin cleanup.

## Repeated components and editors

- When a feature is disabled, pass `null` to `useEventListener`.
- Mount per-cell menu roots only while open, or share one root. Preserve trigger identity, keyboard focus, touch gestures, and nested menus.
- Give layout effects explicit dependencies. For components without visible content, skip layout reads.
- Build cell editors through `useLazyEditorMount`. For text operations across cells, use `getCellDocuments` and `writeCellCode`.
- `getAllEditorViews` and `getCellEditorView` return only built editors. For an explicit action, use `ensureCellEditorView`. To build and focus an editor, use `focusCellEditor`.
