/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue, useSetAtom } from "jotai";
import { sourceNames, sources } from "@/components/app-config/setting-source";
import { settingDialogAtom } from "@/components/app-config/state";
import { displayedConfigurationAtom } from "@/core/config/configuration";
import { useAppConfig, useResolvedMarimoConfig } from "@/core/config/config";
import type { AppConfig } from "@/core/config/config-schema";
import { getAppWidths } from "@/core/config/widths";
import { useRequestClient } from "@/core/network/requests";
import type { ActionButton } from "./types";

export function useConfigActions() {
  const [config] = useResolvedMarimoConfig();
  const configuration = useAtomValue(displayedConfigurationAtom);
  const setSettingsSource = useSetAtom(settingDialogAtom);
  const appConfig = useAppConfig();
  const { saveAppConfig, saveUserConfig } = useRequestClient();

  // The host document carries the saved config back.
  const handleAppConfig = async (values: Partial<AppConfig>) => {
    await saveAppConfig({ config: values });
  };

  const actions: ActionButton[] = [
    ...sources
      .filter((source) =>
        configuration?.sources.some((item) => item.id === source),
      )
      .map((source) => ({
        label: `${sourceNames[source]} settings`,
        additionalKeywords: ["preferences", "options", "configuration"],
        handle: () => setSettingsSource(source),
      })),
    ...getAppWidths()
      .filter((width) => width !== appConfig.width)
      .map((width) => ({
        label: `App config > Set width=${width}`,
        handle: () => {
          handleAppConfig({
            width: width,
          });
        },
      })),
    {
      label: "Config > Set theme: dark",
      handle: () => {
        saveUserConfig([{ path: ["display", "theme"], value: "dark" }]);
      },
    },
    {
      label: "Config > Set theme: light",
      handle: () => {
        saveUserConfig([{ path: ["display", "theme"], value: "light" }]);
      },
    },
    {
      label: "Config > Set theme: system",
      handle: () => {
        saveUserConfig([{ path: ["display", "theme"], value: "system" }]);
      },
    },
    {
      label: "Config > Switch keymap to VIM",
      hidden: config.keymap.preset === "vim",
      handle: () => {
        saveUserConfig([{ path: ["keymap", "preset"], value: "vim" }]);
      },
    },
    {
      // Adding VIM here to make it easy to search
      label: "Config > Switch keymap to default (current: VIM)",
      hidden: config.keymap.preset === "default",
      handle: () => {
        saveUserConfig([{ path: ["keymap", "preset"], value: "default" }]);
      },
    },
    {
      label: "Config > Disable GitHub Copilot",
      handle: () => {
        saveUserConfig([{ path: ["completion", "copilot"], value: false }]);
      },
      hidden: config.completion.copilot !== "github",
    },
    {
      label: "Config > Enable GitHub Copilot",
      handle: () => {
        saveUserConfig([{ path: ["completion", "copilot"], value: "github" }]);
      },
      hidden: config.completion.copilot === "github",
    },
    {
      label: "Config > Disable reference highlighting",
      hidden: !config.display.reference_highlighting,
      handle: () => {
        saveUserConfig([
          { path: ["display", "reference_highlighting"], value: false },
        ]);
      },
    },
    {
      label: "Config > Enable reference highlighting",
      hidden: config.display.reference_highlighting,
      handle: () => {
        saveUserConfig([
          { path: ["display", "reference_highlighting"], value: true },
        ]);
      },
    },
    {
      label: "Config > Disable code lens",
      hidden: !(config.display.code_lens ?? true),
      handle: () => {
        saveUserConfig([{ path: ["display", "code_lens"], value: false }]);
      },
    },
    {
      label: "Config > Enable code lens",
      hidden: config.display.code_lens ?? true,
      handle: () => {
        saveUserConfig([{ path: ["display", "code_lens"], value: true }]);
      },
    },
    {
      label: "Config > Set cell output area: above",
      hidden: config.display.cell_output === "above",
      handle: () => {
        saveUserConfig([{ path: ["display", "cell_output"], value: "above" }]);
      },
    },
    {
      label: "Config > Set cell output area: below",
      hidden: config.display.cell_output === "below",
      handle: () => {
        saveUserConfig([{ path: ["display", "cell_output"], value: "below" }]);
      },
    },
  ];

  return actions.filter((a) => !a.hidden);
}
