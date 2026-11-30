# Frontend Guidelines

## Key Principles

- Write clear, maintainable code over clever/short syntax
- Use TypeScript with proper typing for all code
- Use functional programming patterns; avoid classes
- Favor composition over inheritance
- Reduce code duplication, if you see code that is repeated, refactor it to a function or component. This standardizes the codebase.

## Naming Conventions

- **Directories**: lowercase with dashes (`components/auth-wizard/`)
- **Components**: PascalCase (`DashboardMenu.tsx`)
- **Variables**: descriptive with auxiliary verbs (`isLoading`, `hasError`, `canSubmit`)

## Testing

### Unit Tests

Tests live alongside source files or in `__tests__` directories.

```bash
pnpm turbo --filter @marimo-team/frontend test                            # All tests
pnpm turbo --filter @marimo-team/frontend test src/__tests__/lru.test.ts  # Specific file
```

Best practices:
- test edge cases
- use descriptive names
- group with `describe`
- prefer complete assertions over individual property checks (e.g., `expect(result).toEqual(expected)` rather than checking each property separately)

### E2E Tests

E2E tests use Playwright. See [e2e-tests/README.md](e2e-tests/README.md) for details.

## Code Quality

Avoid as much as possible using type assertions as they can cause runtime errors. Instead, use type guards, type predicates and error handling.
```typescript
callFunction(x as T) // Avoid this
```

- Use logNever or assertNever to handle exhaustive switch cases.
```typescript
switch (value) {
  case "a":
    break;
  default:
    logNever(value);
}
```

- Keep comments minimal. Comments should only explain "why", not "what".

## Performance in repeated components

- For shared DOM subscriptions, use `createSharedSubscription` from `src/utils/shared-resource.ts`.
  For shared resources without notifications, use `createSharedResource` from the same module.
  Define these subscriptions at module scope. When the consumer unmounts or the plugin is destroyed, release its subscription.
- For debounced CodeMirror analysis, use `createDebouncedEditorUpdate` from `src/core/codemirror/debounced-editor-update.ts`.
  Read the current state in its compute callback. When the result is unchanged, return `undefined`.
  Call `destroy()` from the plugin's cleanup. Compare positions and metadata as well as array lengths.
- When an optional feature is disabled, pass `null` to `useEventListener`.
- Mount per-cell menu roots only while open, or share one root across the notebook.
  Preserve trigger identity, keyboard focus, touch gestures, and nested menus.
- Give layout effects explicit dependencies. When a component has no visible content, avoid layout reads.
- Test listener, dispatch, and layout-read counts in normal unit tests. Avoid timing thresholds for these guarantees.
  Cover repeated mounts, final cleanup, queued work after destruction, unchanged results, and changed results.

- Build cell editors only through `useLazyEditorMount`. Text operations across cells read and write cell documents (`getCellDocuments`, `writeCellCode`), since `getAllEditorViews` returns only the editors that are built.
- `getCellEditorView` returns a built editor only. Use `ensureCellEditorView` for an explicit action on one cell, and `focusCellEditor` to build and focus one.

### Reusable performance contracts

- Use `isInVscodeExtension()` for environment detection. Do not query the whole document from repeated components.
- Use `withFullScreenAsRoot` and `withSmartCollisionBoundary` for portals. Their shared container resolver crosses shadow roots once per mount.
  Create HOCs at module scope to preserve component identity.
- Subscribe to the smallest per-cell value that the component displays.
  For event handlers that only flush edits, use `useNotebookDocumentFlush` without subscribing to sync status.
- Preserve array and object identity when selector results have not changed.
  Check identity with `toBe`, and check changed results separately. See `core/cells/__tests__/layout.test.ts`.
- For render isolation, use `createRenderTracker` from `src/__tests__/render-tracker.ts` with React `Profiler`.
  Reset after mount effects settle. Assert affected IDs and counts after each action.
  Profiler counts committed subtree renders, including child updates, rather than component function calls.
  Test small and larger collections. See `components/editor/__tests__/cell-renders.test.tsx`.
- Keep cleanup with the resource owner. Return release functions from effects and call them from plugin destruction.
  Reuse the shared resource helpers above. Prefer composition over disposable base classes.
- Keep deterministic performance assertions in ordinary `*.test.ts(x)` files so the standard test suite runs them.
  Spy on the expensive operation: document queries, listener registrations, editor dispatches, or layout reads.
  Assert unchanged work performs zero operations. Check mount, update, cleanup, and remount behavior.
