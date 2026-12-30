/* Copyright 2026 Marimo. All rights reserved. */

import { isEqual } from "lodash-es";
import { useInternalStateWithSync } from "@/hooks/useInternalStateWithSync";

/**
 * Holds input that is shown to the user but may not be sent to Python yet,
 * such as the out-of-range year 0002 on the way to typing 2025.
 *
 * The draft is discarded when `value` changes or the element is reset.
 */
export function useDraftValue<T>(value: T, resetKey: number | undefined) {
  const [state, setState] = useInternalStateWithSync(
    { value, resetKey },
    isEqual,
  );
  const setDraft = (draft: T) => setState({ value: draft, resetKey });
  return [state.value, setDraft] as const;
}
