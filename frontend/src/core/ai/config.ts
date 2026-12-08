/* Copyright 2026 Marimo. All rights reserved. */

import type { Role } from "@marimo-team/llm-info";
import { atom } from "jotai";
import type { QualifiedModelId } from "@/core/ai/ids/ids";
import { resolvedMarimoConfigAtom } from "@/core/config/config";
import type { AIModelKey, CopilotMode } from "@/core/config/config-schema";
import { useRequestClient } from "@/core/network/requests";

// Extract only the supported roles from the Role type
export type SupportedRole = Extract<Role, "chat" | "autocomplete" | "edit">;

export const aiEditModelAtom = atom((get) => {
  const models = get(resolvedMarimoConfigAtom).ai?.models;
  return models?.edit_model || models?.chat_model || null;
});

const getModelKeyForRole = (forRole: SupportedRole): AIModelKey | null => {
  switch (forRole) {
    case "chat":
      return "chat_model";
    case "autocomplete":
      return "autocomplete_model";
    case "edit":
      return "edit_model";
  }
};

/**
 * Hook for saving AI config changes
 */
export const useAIConfigActions = () => {
  const { saveUserConfig } = useRequestClient();

  const saveModelChange = async (
    model: QualifiedModelId,
    forRole: SupportedRole,
  ) => {
    const modelKey = getModelKeyForRole(forRole);

    if (!modelKey) {
      return;
    }

    await saveUserConfig([{ path: ["ai", "models", modelKey], value: model }]);
  };

  const saveModeChange = async (newMode: CopilotMode) => {
    await saveUserConfig([{ path: ["ai", "mode"], value: newMode }]);
  };

  return { saveModelChange, saveModeChange };
};
