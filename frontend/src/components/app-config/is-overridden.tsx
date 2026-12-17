/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue } from "jotai";
import { get, has } from "lodash-es";
import { FolderCog2 } from "lucide-react";
import { useCallback, useContext } from "react";
import type {
  Control,
  ControllerRenderProps,
  FieldPath,
  FieldPathValue,
} from "react-hook-form";
import { FormField, FormLabel } from "@/components/ui/form";
import { Tooltip } from "@/components/ui/tooltip";
import { configOverridesAtom, userConfigAtom } from "@/core/config/config";
import { displayedConfigurationAtom } from "@/core/config/configuration";
import type { UserConfig } from "@/core/config/config-schema";
import {
  SettingSourceContext,
  settingOrigin,
  sourceNames,
} from "./setting-source";
import { Kbd } from "../ui/kbd";

export interface ConfigOverride<T> {
  name?: FieldPath<UserConfig>;
  origin?: ReturnType<typeof settingOrigin>;
  isOverridden: boolean;
  sourceLabel?: string;
  /**
   * The effective value: the project config value when overridden, otherwise
   * the user's own value.
   */
  value: T;
  userValue: unknown;
  projectValue: unknown;
}

function resolveOverride<T>({
  userConfig,
  overrides,
  name,
  value,
}: {
  userConfig: UserConfig;
  overrides: unknown;
  name: FieldPath<UserConfig>;
  value: T;
}): ConfigOverride<T> {
  const userValue = get(userConfig, name);
  const projectValue = get(overrides as UserConfig, name);
  // A setting is overridden when the project config specifies the path at all
  // (so it stays locked even if the value equals the user's, or is `null`).
  const isOverridden = has(overrides, name);
  return {
    isOverridden,
    userValue,
    projectValue,
    value: isOverridden ? (projectValue as T) : value,
  };
}

/**
 * Returns a function that resolves a form field against the project config
 * overrides (e.g. `pyproject.toml`).
 *
 * The returned function is a plain callback (not a hook), so it's safe to call
 * inside `FormField` render callbacks and loops.
 */
export function useConfigOverride(): <T>(
  name: FieldPath<UserConfig>,
  value: T,
) => ConfigOverride<T> {
  const editor = useContext(SettingSourceContext);
  const userConfig = useAtomValue(userConfigAtom);
  const overrides = useAtomValue(configOverridesAtom);
  const configuration = useAtomValue(displayedConfigurationAtom);
  return useCallback(
    <T,>(name: FieldPath<UserConfig>, value: T): ConfigOverride<T> => {
      if (!configuration) {
        return resolveOverride({ userConfig, overrides, name, value });
      }
      if (editor) {
        const origin = settingOrigin(configuration, editor.source, name);
        return {
          name,
          origin,
          value,
          isOverridden: Boolean(origin.external),
          sourceLabel: origin.external?.label,
          userValue: get(configuration.source_values[editor.source], name),
          projectValue: get(configuration.effective_config, name),
        };
      }
      const path = name.split(".");
      const origin = configuration.provenance.find(
        (origin) =>
          !["user", "default", "inferred"].includes(origin.source_id) &&
          path.every((part, index) => origin.path[index] === part),
      );
      const effective = get(configuration.effective_config, path);
      return {
        isOverridden: origin !== undefined,
        sourceLabel: configuration.sources.find(
          (source) => source.id === origin?.source_id,
        )?.label,
        userValue: get(configuration.source_values.user, path),
        projectValue: effective,
        value: origin ? (effective as T) : value,
      };
    },
    [userConfig, overrides, configuration, editor],
  );
}

/**
 * A `FormField` that resolves the field against the project config overrides.
 */
export function OverriddenFormField<TName extends FieldPath<UserConfig>>({
  control,
  name,
  disabled,
  render,
}: {
  control: Control<UserConfig>;
  name: TName;
  disabled?: boolean;
  render: (args: {
    field: ControllerRenderProps<UserConfig, TName>;
    override: ConfigOverride<FieldPathValue<UserConfig, TName>>;
  }) => React.ReactElement;
}) {
  const getOverride = useConfigOverride();
  const editor = useContext(SettingSourceContext);
  if (editor?.source === "notebook" && name === "runtime.auto_instantiate") {
    return null;
  }
  return (
    <FormField
      control={control}
      name={name}
      disabled={disabled}
      render={({ field }) =>
        render({
          field,
          // `field.value` is `FieldPathValue<UserConfig, TName>`, but the deep
          // conditional type doesn't reduce for the compiler, so we narrow it.
          override: getOverride(name, field.value) as ConfigOverride<
            FieldPathValue<UserConfig, TName>
          >,
        })
      }
    />
  );
}

/**
 * Shared explanation shown in override tooltips, so the wording stays
 * consistent across the badge and the disabled-wrapper.
 */
const OverriddenExplanation = ({
  sourceLabel = "pyproject.toml",
}: {
  sourceLabel?: string;
}) => (
  <>
    <p>
      This setting is overridden by{" "}
      <Kbd className="inline mx-px">{sourceLabel}</Kbd>.
    </p>
    <p>To change it, edit that configuration source directly.</p>
  </>
);

/**
 * Wraps a component and shows a tooltip if the user config is overridden by the
 * project config.
 */
export const DisableIfOverridden = ({
  name,
  children,
}: {
  name: FieldPath<UserConfig>;
  children: React.ReactNode;
}) => {
  const { isOverridden, sourceLabel } = useConfigOverride()(name, undefined);
  return isOverridden ? (
    <Tooltip
      delayDuration={200}
      content={
        <div className="flex flex-col gap-2">
          <OverriddenExplanation sourceLabel={sourceLabel} />
        </div>
      }
    >
      <div className="text-muted-foreground opacity-80 cursor-not-allowed *:pointer-events-none">
        {children}
      </div>
    </Tooltip>
  ) : (
    children
  );
};

export const IsOverridden = ({
  override,
}: {
  override: ConfigOverride<unknown>;
}) => {
  const editor = useContext(SettingSourceContext);
  const { name, origin } = override;
  if (editor && name?.startsWith("ai.custom_providers.")) {
    return null;
  }
  if (editor && name && origin) {
    const { inherited, overriddenBy } = origin;
    return (
      <span className="flex empty:hidden flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
        {!origin.configured &&
          !overriddenBy &&
          !origin.external &&
          inherited && (
            <button
              type="button"
              className="hover:underline"
              onClick={() => editor.navigate(inherited, name)}
            >
              Inherited from {sourceNames[inherited]} ↗
            </button>
          )}
        {overriddenBy && (
          <button
            type="button"
            className="hover:underline text-primary"
            onClick={() => editor.navigate(overriddenBy, name)}
          >
            Overridden by {sourceNames[overriddenBy]} ↗
          </button>
        )}
        {origin.external && <span>Overridden by {origin.external.label}</span>}
      </span>
    );
  }
  if (!override.isOverridden) {
    return null;
  }

  return (
    <Tooltip
      content={
        <div className="flex flex-col gap-2">
          <OverriddenExplanation sourceLabel={override.sourceLabel} />
          <p>
            User value: <strong>{String(override.userValue)}</strong>
            <br />
            Effective value: <strong>{String(override.projectValue)}</strong>
          </p>
        </div>
      }
    >
      <span className="text-(--amber-12) text-xs flex items-center gap-1 border rounded px-2 py-1 bg-(--amber-2) border-(--amber-6) ml-1">
        <FolderCog2 className="w-3 h-3" />
        Overridden by {override.sourceLabel ?? "pyproject.toml"}
      </span>
    </Tooltip>
  );
};

export function SettingLabel({
  override,
  ...props
}: React.ComponentProps<typeof FormLabel> & {
  override: ConfigOverride<unknown>;
}) {
  return (
    <div
      data-setting={override.name}
      tabIndex={-1}
      className="setting-label flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded focus:outline-none"
    >
      <FormLabel {...props} />
      <IsOverridden override={override} />
    </div>
  );
}

export function ResetSetting({
  override,
}: {
  override: ConfigOverride<unknown>;
}) {
  const editor = useContext(SettingSourceContext);
  const { name, origin } = override;
  if (
    !editor ||
    !name ||
    !origin?.configured ||
    name.startsWith("ai.custom_providers.")
  ) {
    return null;
  }
  const status = `Modified in ${sourceNames[editor.source]}`;
  return (
    <>
      <span className="setting-modified" title={status}>
        <span className="sr-only">{status}</span>
      </span>
      <button
        type="button"
        className="w-fit text-xs text-muted-foreground hover:text-foreground hover:underline"
        aria-label={`Reset ${name}`}
        onClick={() => editor.reset(name)}
      >
        Reset
      </button>
    </>
  );
}
