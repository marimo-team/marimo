/* Copyright 2026 Marimo. All rights reserved. */

import type { Role } from "@marimo-team/llm-info";
import type { QualifiedModelId } from "@/core/ai/ids/ids";
import type {
  AIModelKey,
  CopilotMode,
  UserConfig,
} from "@/core/config/config-schema";
import { useRequestClient } from "@/core/network/requests";

// Extract only the supported roles from the Role type
export type SupportedRole = Extract<Role, "chat" | "autocomplete" | "edit">;

interface AiConfigPatch {
  mode?: CopilotMode;
  models?: Partial<NonNullable<NonNullable<UserConfig["ai"]>["models"]>>;
}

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

  const saveConfig = async (aiConfig: AiConfigPatch) => {
    const newConfig = { ai: aiConfig };
    await saveUserConfig({ config: newConfig });
  };

  const saveModelChange = async (
    model: QualifiedModelId,
    forRole: SupportedRole,
  ) => {
    const modelKey = getModelKeyForRole(forRole);

    if (!modelKey) {
      return;
    }

    const newConfig: AiConfigPatch = {
      models: { [modelKey]: model },
    };

    await saveConfig(newConfig);
  };

  const saveModeChange = async (newMode: CopilotMode) => {
    const newConfig: AiConfigPatch = { mode: newMode };

    await saveConfig(newConfig);
  };

  return { saveModelChange, saveModeChange };
};
