/* Copyright 2026 Marimo. All rights reserved. */

import { useMediaQuery } from "@uidotdev/usehooks";
import { atom, useAtom, useAtomValue, useSetAtom } from "jotai";
import { AlertTriangleIcon, ArrowUpRightIcon } from "lucide-react";
import React, { useEffect, useId, useRef, useState } from "react";
import { useLocale } from "react-aria";
import { useForm } from "react-hook-form";
import { MinimalShortcut } from "@/components/shortcuts/renderShortcut";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { acceptCompletionOnEnterAtom } from "@/core/codemirror/completion/accept-on-enter-atom";
import {
  Form,
  FormControl,
  FormDescription,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { Kbd } from "@/components/ui/kbd";
import { NativeSelect } from "@/components/ui/native-select";
import { NumberField } from "@/components/ui/number-field";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { KEYMAP_PRESETS } from "@/core/codemirror/keymaps/keymaps";
import { capabilitiesAtom } from "@/core/config/capabilities";
import { useUserConfig } from "@/core/config/config";
import {
  PackageManagerNames,
  TYPE_INFERENCE_MODES,
  type UserConfig,
} from "@/core/config/config-schema";
import { canEditConfigurationAtom } from "@/core/config/configuration";
import { dequal } from "dequal";
import { getAppWidths } from "@/core/config/widths";
import { marimoVersionAtom } from "@/core/meta/state";
import { viewStateAtom } from "@/core/mode";
import { activeNotebookAtom } from "@/core/session/active-notebook";
import { useRequestClient } from "@/core/network/requests";
import { isWasm } from "@/core/wasm/utils";
import { useDebouncedCallback } from "@/hooks/useDebounce";
import { Banner } from "@/plugins/impl/common/error-banner";
import { THEMES } from "@/theme/useTheme";
import { arrayToggle } from "@/utils/arrays";
import { autoPopulateModels } from "../ai/ai-utils";
import { keyboardShortcutsAtom } from "../editor/controls/keyboard-shortcuts";
import { Badge } from "../ui/badge";
import { ExternalLink } from "../ui/links";
import { Tooltip } from "../ui/tooltip";
import { AiConfig } from "./ai-config";
import { pendingConfigSavesAtom } from "./state";
import { formItemClasses, SettingGroup } from "./common";
import { DataForm } from "./data-form";
import { getDirtyConfigurationChanges } from "./get-configuration-changes";
import {
  IsOverridden,
  OverriddenFormField,
  useConfigOverride,
} from "./is-overridden";
import { OptionalFeatures } from "./optional-features";
import "./user-config-form.css";

const categories = [
  {
    id: "editor",
    label: "Editor",
  },
  {
    id: "display",
    label: "Display",
  },
  {
    id: "packageManagementAndData",
    label: "Packages & Data",
  },
  {
    id: "runtime",
    label: "Runtime",
  },
  {
    id: "ai",
    label: "AI",
  },
  {
    id: "optionalDeps",
    label: "Optional Dependencies",
  },
  {
    id: "labs",
    label: "Labs",
  },
] as const;

export type SettingCategoryId = (typeof categories)[number]["id"];

export const activeUserConfigCategoryAtom = atom<SettingCategoryId>(
  categories[0].id,
);

const FORM_DEBOUNCE = 100; // ms;
const LOCALE_SYSTEM_VALUE = "__system__";

export const UserConfigForm: React.FC = () => {
  const notebook = useAtomValue(activeNotebookAtom);
  return <ConfigurationEditor key={notebook?.id ?? "disconnected"} />;
};

const ConfigurationEditor: React.FC = () => {
  const [config] = useUserConfig();
  const canEdit = useAtomValue(canEditConfigurationAtom);
  const [saveError, setSaveError] = useState<string | null>(null);
  const isWideLayout = useMediaQuery("(min-width: 640px)");
  const [acceptOnEnter, setAcceptOnEnter] = useAtom(
    acceptCompletionOnEnterAtom,
  );
  const formElement = useRef<HTMLFormElement>(null);
  const setKeyboardShortcutsOpen = useSetAtom(keyboardShortcutsAtom);
  const [activeCategory, setActiveCategory] = useAtom(
    activeUserConfigCategoryAtom,
  );

  let capabilities = useAtomValue(capabilitiesAtom);
  const isHome = useAtomValue(viewStateAtom).mode === "home";
  // The home page does not fetch kernel capabilities, so we just turn them all on
  if (isHome) {
    capabilities = {
      terminal: true,
      pylsp: true,
      ty: true,
      basedpyright: true,
      pyrefly: true,
    };
  }

  const marimoVersion = useAtomValue(marimoVersionAtom);
  const { locale } = useLocale();
  const { saveUserConfig } = useRequestClient();
  const setPendingConfigSaves = useSetAtom(pendingConfigSavesAtom);

  // Create form
  const form = useForm<UserConfig>({
    defaultValues: config,
    values: config,
    resetOptions: { keepDirtyValues: true },
  });

  const onSubmitNotDebounced = async (values: UserConfig) => {
    if (!canEdit) {
      return;
    }
    const changes = getDirtyConfigurationChanges(
      values,
      form.formState.dirtyFields,
      form.formState.touchedFields,
    );
    if (changes.length === 0) {
      setSaveError(null);
      return;
    }

    // Auto-populate AI models when credentials are set.
    if (changes.some((change) => change.path[0] === "ai")) {
      const { chatModel, editModel } = autoPopulateModels(values.ai);
      for (const [key, model] of [
        ["chat_model", chatModel],
        ["edit_model", editModel],
      ] as const) {
        if (!model) {
          continue;
        }
        form.setValue(`ai.models.${key}`, model);
        const existing = changes.findIndex(
          (change) => change.path.join(".") === `ai.models.${key}`,
        );
        if (existing !== -1) {
          changes.splice(existing, 1);
        }
        changes.push({ path: ["ai", "models", key], value: model });
      }
    }

    const submitted = structuredClone(form.getValues());
    await saveUserConfig(changes);
    setSaveError(null);
    if (dequal(form.getValues(), submitted)) {
      form.reset(form.getValues());
    }
  };
  const onSubmit = useDebouncedCallback((values: UserConfig) => {
    const save = onSubmitNotDebounced(values);

    setPendingConfigSaves((count) => count + 1);
    void save
      .finally(() => {
        setPendingConfigSaves((count) => Math.max(0, count - 1));
      })
      .catch((error: unknown) => {
        setSaveError(error instanceof Error ? error.message : String(error));
      });
  }, FORM_DEBOUNCE);

  useEffect(() => () => onSubmit.cancel(), [onSubmit]);

  const isWasmRuntime = isWasm();
  const getOverride = useConfigOverride();
  const htmlCheckboxId = useId();
  const ipynbCheckboxId = useId();

  const renderBody = () => {
    switch (activeCategory) {
      case "editor":
        return (
          <>
            <SettingGroup title="Autosave">
              <OverriddenFormField
                control={form.control}
                name="save.autosave"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <FormLabel>Autosave</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="autosave-checkbox"
                        checked={override.value === "after_delay"}
                        disabled={field.disabled || override.isOverridden}
                        onCheckedChange={(checked) => {
                          field.onChange(checked ? "after_delay" : "off");
                        }}
                      />
                    </FormControl>
                    <FormDescription>
                      Automatically save changes to the notebook.
                    </FormDescription>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="save.autosave_delay"
                render={({ field, override }) => {
                  const autosave = getOverride(
                    "save.autosave",
                    form.getValues("save.autosave"),
                  );
                  return (
                    <FormItem className={formItemClasses}>
                      <FormLabel>Autosave delay (seconds)</FormLabel>
                      <FormDescription>
                        Time to wait after the last change before saving.
                      </FormDescription>
                      <FormControl>
                        <NumberField
                          aria-label="Autosave delay"
                          data-testid="autosave-delay-input"
                          className="m-0 w-24"
                          isDisabled={
                            autosave.value !== "after_delay" ||
                            override.isOverridden
                          }
                          {...field}
                          value={override.value / 1000}
                          minValue={1}
                          onChange={(value) => {
                            field.onChange(value * 1000);
                            if (!Number.isNaN(value)) {
                              onSubmit(form.getValues());
                            }
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  );
                }}
              />
              {/* auto_download is a runtime setting in the backend, but it makes
               * more sense as an autosave setting. */}
              <OverriddenFormField
                control={form.control}
                name="runtime.default_auto_download"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col gap-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Save cell outputs as</FormLabel>
                      <FormDescription>
                        When enabled, marimo will periodically save notebooks in
                        your selected formats (HTML, IPYNB) to a folder named{" "}
                        <Kbd className="inline">__marimo__</Kbd> next to your
                        notebook file.
                      </FormDescription>
                      <FormControl>
                        <div className="flex gap-4">
                          <div className="flex items-center space-x-2">
                            <Checkbox
                              id={htmlCheckboxId}
                              checked={
                                Array.isArray(override.value) &&
                                override.value.includes("html")
                              }
                              disabled={override.isOverridden}
                              onCheckedChange={() => {
                                const currentValue = Array.isArray(field.value)
                                  ? field.value
                                  : [];
                                field.onChange(
                                  arrayToggle(currentValue, "html"),
                                );
                              }}
                            />
                            <FormLabel htmlFor={htmlCheckboxId}>HTML</FormLabel>
                          </div>
                          <div className="flex items-center space-x-2">
                            <Checkbox
                              id={ipynbCheckboxId}
                              checked={
                                Array.isArray(override.value) &&
                                override.value.includes("ipynb")
                              }
                              disabled={override.isOverridden}
                              onCheckedChange={() => {
                                const currentValue = Array.isArray(field.value)
                                  ? field.value
                                  : [];
                                field.onChange(
                                  arrayToggle(currentValue, "ipynb"),
                                );
                              }}
                            />
                            <FormLabel htmlFor={ipynbCheckboxId}>
                              IPYNB
                            </FormLabel>
                          </div>
                        </div>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
            </SettingGroup>
            <SettingGroup title="Formatting">
              <OverriddenFormField
                control={form.control}
                name="save.format_on_save"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <FormLabel>Format on save</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="format-on-save-checkbox"
                        checked={override.value}
                        disabled={field.disabled || override.isOverridden}
                        onCheckedChange={(checked) => {
                          field.onChange(checked);
                        }}
                      />
                    </FormControl>
                    <FormDescription>
                      Automatically format code when saving the notebook.
                    </FormDescription>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="formatting.line_length"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Line length</FormLabel>
                      <FormDescription>
                        Maximum line length when formatting code.
                      </FormDescription>
                      <FormControl>
                        <NumberField
                          aria-label="Line length"
                          data-testid="line-length-input"
                          className="m-0 w-24"
                          {...field}
                          value={override.value}
                          isDisabled={override.isOverridden}
                          minValue={1}
                          maxValue={1000}
                          onChange={(value) => {
                            // Ignore NaN
                            field.onChange(value);
                            if (!Number.isNaN(value)) {
                              onSubmit(form.getValues());
                            }
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
              {!isWasmRuntime && (
                <OverriddenFormField
                  control={form.control}
                  name="formatting.infer_types"
                  render={({ field, override }) => (
                    <div className="settings-field flex flex-col space-y-1">
                      <FormItem className={formItemClasses}>
                        <FormLabel>Infer types on save</FormLabel>
                        <FormDescription>
                          Add inferred type annotations to cell signatures when
                          saving.
                        </FormDescription>
                        <FormControl>
                          <NativeSelect
                            data-testid="infer-types-select"
                            onChange={(e) => field.onChange(e.target.value)}
                            value={override.value}
                            disabled={field.disabled || override.isOverridden}
                            className="inline-flex mr-2"
                          >
                            {TYPE_INFERENCE_MODES.map((option) => (
                              <option value={option} key={option}>
                                {option}
                              </option>
                            ))}
                          </NativeSelect>
                        </FormControl>
                        <FormMessage />
                        <IsOverridden override={override} />
                      </FormItem>
                    </div>
                  )}
                />
              )}
            </SettingGroup>
            <SettingGroup title="Autocomplete">
              <OverriddenFormField
                control={form.control}
                name="completion.activate_on_typing"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Autocomplete</FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="autocomplete-checkbox"
                          checked={override.value}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    <FormDescription>
                      When unchecked, code completion is still available with{" "}
                      <Kbd className="inline-flex">
                        <MinimalShortcut
                          shortcut="cell.complete"
                          className="inline-flex ml-0 tracking-normal opacity-100"
                        />
                      </Kbd>
                      .
                    </FormDescription>
                  </div>
                )}
              />
              <div className="settings-field flex flex-col space-y-1">
                <FormItem className={formItemClasses}>
                  <FormLabel>Accept suggestion on Enter</FormLabel>
                  <FormControl>
                    <Checkbox
                      data-testid="accept-completion-on-enter-checkbox"
                      checked={acceptOnEnter}
                      onCheckedChange={(checked) =>
                        setAcceptOnEnter(Boolean(checked))
                      }
                    />
                  </FormControl>
                </FormItem>
                <FormDescription>
                  When unchecked, pressing <Kbd className="inline">Enter</Kbd>{" "}
                  inserts a new line instead of accepting an autocomplete
                  suggestion. Use <Kbd className="inline">Tab</Kbd> to accept
                  suggestions.
                </FormDescription>
              </div>
              <OverriddenFormField
                control={form.control}
                name="completion.signature_hint_on_typing"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Signature hints</FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="signature-hint-on-type-checkbox"
                          checked={override.value ?? false}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    <FormDescription>
                      Display signature hints while typing within function
                      calls.
                    </FormDescription>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="completion.auto_close_pairs"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Auto-close pairs</FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="auto-close-pairs-checkbox"
                          checked={override.value ?? true}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    <FormDescription>
                      Automatically insert closing brackets{" "}
                      <code className="text-xs">{"()"}</code>,{" "}
                      <code className="text-xs">{"[]"}</code>,{" "}
                      <code className="text-xs">{"{}"}</code>, and quotes{" "}
                      <code className="text-xs">{`""`}</code>,{" "}
                      <code className="text-xs">{`''`}</code> when opening one.
                    </FormDescription>
                  </div>
                )}
              />
            </SettingGroup>
            <SettingGroup title="Keymap">
              <Button
                variant="link"
                className="h-auto self-start gap-1 p-0"
                type="button"
                onClick={() => setKeyboardShortcutsOpen(true)}
              >
                Edit keyboard shortcuts
                <ArrowUpRightIcon className="h-3.5 w-3.5" aria-hidden={true} />
              </Button>
              <OverriddenFormField
                control={form.control}
                name="keymap.preset"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Keymap</FormLabel>
                      <FormControl>
                        <NativeSelect
                          data-testid="keymap-select"
                          onChange={(e) => field.onChange(e.target.value)}
                          value={override.value}
                          disabled={field.disabled || override.isOverridden}
                          className="inline-flex mr-2"
                        >
                          {KEYMAP_PRESETS.map((option) => (
                            <option value={option} key={option}>
                              {option}
                            </option>
                          ))}
                        </NativeSelect>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="keymap.destructive_delete"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Destructive delete</FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="destructive-delete-checkbox"
                          checked={override.value}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    <FormDescription className="flex items-center gap-1">
                      Allow deleting non-empty cells
                      <Tooltip
                        content={
                          <div className="max-w-xs">
                            <strong>Use with caution:</strong> Deleting cells
                            with code can lose work and computed results since
                            variables are removed from memory.
                          </div>
                        }
                      >
                        <AlertTriangleIcon className="w-3 h-3 text-(--amber-11)" />
                      </Tooltip>
                    </FormDescription>
                  </div>
                )}
              />
            </SettingGroup>
            <SettingGroup title="Language servers">
              <FormDescription>
                See the{" "}
                <ExternalLink href="https://docs.marimo.io/guides/editor_features/language_server/">
                  docs
                </ExternalLink>{" "}
                for more information about language server support.{" "}
                <strong>Note:</strong> When using multiple language servers,
                different features may conflict.
              </FormDescription>

              <OverriddenFormField
                control={form.control}
                name="language_servers.pylsp.enabled"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col gap-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        Python Language Server (
                        <ExternalLink href="https://github.com/python-lsp/python-lsp-server">
                          docs
                        </ExternalLink>
                        )
                      </FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="pylsp-checkbox"
                          checked={override.value}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    {override.value && !capabilities.pylsp && (
                      <Banner kind="danger">
                        The Python Language Server is not available in your
                        current environment. Please install{" "}
                        <Kbd className="inline">python-lsp-server</Kbd> in your
                        environment.
                      </Banner>
                    )}
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="language_servers.basedpyright.enabled"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col gap-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        basedpyright (
                        <ExternalLink href="https://github.com/DetachHead/basedpyright">
                          docs
                        </ExternalLink>
                        )
                      </FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="basedpyright-checkbox"
                          checked={override.value}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    {override.value && !capabilities.basedpyright && (
                      <Banner kind="danger">
                        basedpyright is not available in your current
                        environment. Please install{" "}
                        <Kbd className="inline">basedpyright</Kbd> in your
                        environment.
                      </Banner>
                    )}
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="language_servers.pyrefly.enabled"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col gap-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        Pyrefly (
                        <ExternalLink href="https://github.com/facebook/pyrefly">
                          docs
                        </ExternalLink>
                        )
                      </FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="pyrefly-checkbox"
                          checked={override.value}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    {override.value && !capabilities.pyrefly && (
                      <Banner kind="danger">
                        Pyrefly is not available in your current environment.
                        Please install <Kbd className="inline">pyrefly</Kbd> in
                        your environment.
                      </Banner>
                    )}
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="language_servers.ty.enabled"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col gap-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        ty (
                        <ExternalLink href="https://github.com/astral-sh/ty">
                          docs
                        </ExternalLink>
                        )
                      </FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="ty-checkbox"
                          checked={override.value}
                          disabled={field.disabled || override.isOverridden}
                          onCheckedChange={(checked) => {
                            field.onChange(Boolean(checked));
                          }}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                    {override.value && !capabilities.ty && (
                      <Banner kind="danger">
                        ty is not available in your current environment. Please
                        install <Kbd className="inline">ty</Kbd> in your
                        environment.
                      </Banner>
                    )}
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="diagnostics.enabled"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <FormLabel>
                      <Badge variant="defaultOutline" className="mr-2">
                        Beta
                      </Badge>
                      Diagnostics
                    </FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="diagnostics-checkbox"
                        checked={override.value}
                        disabled={field.disabled || override.isOverridden}
                        onCheckedChange={(checked) => {
                          field.onChange(Boolean(checked));
                        }}
                      />
                    </FormControl>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>
                )}
              />
            </SettingGroup>
          </>
        );
      case "display":
        return (
          <>
            <SettingGroup title="Display">
              <OverriddenFormField
                control={form.control}
                name="display.default_width"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Default width</FormLabel>
                      <FormDescription>
                        The default app width for new notebooks; overridden by
                        "width" in the application config.
                      </FormDescription>
                      <FormControl>
                        <NativeSelect
                          data-testid="user-config-width-select"
                          onChange={(e) => field.onChange(e.target.value)}
                          value={override.value}
                          disabled={field.disabled || override.isOverridden}
                          className="inline-flex mr-2"
                        >
                          {getAppWidths().map((option) => (
                            <option value={option} key={option}>
                              {option}
                            </option>
                          ))}
                        </NativeSelect>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.theme"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Theme</FormLabel>
                      <FormDescription>
                        This theme will be applied to the user's configuration;
                        it does not affect theme when sharing the notebook.
                      </FormDescription>
                      <FormControl>
                        <NativeSelect
                          data-testid="theme-select"
                          onChange={(e) => field.onChange(e.target.value)}
                          value={override.value}
                          disabled={field.disabled || override.isOverridden}
                          className="inline-flex mr-2"
                        >
                          {THEMES.map((option) => (
                            <option value={option} key={option}>
                              {option}
                            </option>
                          ))}
                        </NativeSelect>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.code_editor_font_size"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <FormLabel>Code editor font size (px)</FormLabel>
                    <FormControl>
                      <span className="inline-flex mr-2">
                        <NumberField
                          aria-label="Code editor font size"
                          data-testid="code-editor-font-size-input"
                          className="m-0 w-24"
                          {...field}
                          value={override.value}
                          isDisabled={override.isOverridden}
                          minValue={8}
                          maxValue={32}
                          onChange={(value) => {
                            field.onChange(value);
                            onSubmit(form.getValues());
                          }}
                        />
                      </span>
                    </FormControl>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.locale"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Locale</FormLabel>
                      <FormDescription>
                        The locale to use for the notebook. If your desired
                        locale is not listed, you can change it manually via{" "}
                        <Kbd className="inline">marimo config show</Kbd>.
                      </FormDescription>
                      <FormControl>
                        <NativeSelect
                          data-testid="locale-select"
                          onChange={(e) => {
                            if (e.target.value === LOCALE_SYSTEM_VALUE) {
                              field.onChange(undefined);
                            } else {
                              field.onChange(e.target.value);
                            }
                          }}
                          value={override.value || LOCALE_SYSTEM_VALUE}
                          disabled={field.disabled || override.isOverridden}
                          className="inline-flex mr-2"
                        >
                          <option value={LOCALE_SYSTEM_VALUE}>System</option>
                          {navigator.languages.map((option) => (
                            <option value={option} key={option}>
                              {option}
                            </option>
                          ))}
                        </NativeSelect>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.reference_highlighting"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Reference highlighting</FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="reference-highlighting-checkbox"
                          checked={override.value}
                          disabled={override.isOverridden}
                          onCheckedChange={field.onChange}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>

                    <FormDescription>
                      Visually emphasizes variables in a cell that are defined
                      elsewhere in the notebook.
                    </FormDescription>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.code_lens"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Code lens</FormLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="code-lens-checkbox"
                          checked={override.value}
                          disabled={override.isOverridden}
                          onCheckedChange={field.onChange}
                        />
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>

                    <FormDescription>
                      Shows inline icons in cell editors for datasources and
                      storage buckets.
                    </FormDescription>
                  </div>
                )}
              />
            </SettingGroup>
            <SettingGroup title="Outputs">
              <OverriddenFormField
                control={form.control}
                name="display.cell_output"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Cell output area</FormLabel>
                      <FormDescription>
                        Where to display cell's output.
                      </FormDescription>
                      <FormControl>
                        <NativeSelect
                          data-testid="cell-output-select"
                          onChange={(e) => field.onChange(e.target.value)}
                          value={override.value}
                          disabled={field.disabled || override.isOverridden}
                          className="inline-flex mr-2"
                        >
                          {["above", "below"].map((option) => (
                            <option value={option} key={option}>
                              {option}
                            </option>
                          ))}
                        </NativeSelect>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
            </SettingGroup>
          </>
        );
      case "packageManagementAndData":
        return (
          <>
            <SettingGroup title="Package management">
              <OverriddenFormField
                control={form.control}
                disabled={isWasmRuntime}
                name="package_management.manager"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <FormLabel>Manager</FormLabel>
                      <FormDescription>
                        When marimo comes across a module that is not installed,
                        you will be prompted to install it using your preferred
                        package manager. Learn more in the{" "}
                        <ExternalLink href="https://docs.marimo.io/guides/editor_features/package_management.html">
                          docs
                        </ExternalLink>
                        .
                        <br />
                        <br />
                        Running marimo in a{" "}
                        <ExternalLink href="https://docs.marimo.io/guides/package_management/inlining_dependencies.html">
                          sandboxed environment
                        </ExternalLink>{" "}
                        is only supported by <Kbd className="inline">uv</Kbd>
                      </FormDescription>
                      <FormControl>
                        <NativeSelect
                          data-testid="package-manager-select"
                          onChange={(e) => field.onChange(e.target.value)}
                          value={override.value}
                          disabled={field.disabled || override.isOverridden}
                          className="inline-flex mr-2"
                        >
                          {PackageManagerNames.map((option) => (
                            <option value={option} key={option}>
                              {option}
                            </option>
                          ))}
                        </NativeSelect>
                      </FormControl>
                      <FormMessage />
                      <IsOverridden override={override} />
                    </FormItem>
                  </div>
                )}
              />
            </SettingGroup>
            <DataForm form={form} onSubmit={onSubmit} />
          </>
        );
      case "runtime":
        return (
          <SettingGroup title="Runtime configuration">
            <OverriddenFormField
              control={form.control}
              name="runtime.auto_instantiate"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>Autorun on startup</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="auto-instantiate-checkbox"
                        disabled={field.disabled || override.isOverridden}
                        checked={override.value}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>

                  <FormDescription>
                    Whether to automatically run all cells on startup.
                  </FormDescription>
                </div>
              )}
            />
            <OverriddenFormField
              control={form.control}
              name="runtime.on_cell_change"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>On cell change</FormLabel>
                    <FormDescription>
                      Whether marimo should automatically run cells or just mark
                      them as stale. If "autorun", marimo will automatically run
                      affected cells when a cell is run or a UI element is
                      interacted with; if "lazy", marimo will mark affected
                      cells as stale but won't re-run them.
                    </FormDescription>
                    <FormControl>
                      <NativeSelect
                        data-testid="on-cell-change-select"
                        onChange={(e) => field.onChange(e.target.value)}
                        value={override.value}
                        disabled={override.isOverridden}
                        className="inline-flex mr-2"
                      >
                        {["lazy", "autorun"].map((option) => (
                          <option value={option} key={option}>
                            {option}
                          </option>
                        ))}
                      </NativeSelect>
                    </FormControl>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>
                </div>
              )}
            />
            <OverriddenFormField
              control={form.control}
              name="runtime.auto_reload"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>On module change</FormLabel>
                    <FormDescription>
                      Whether marimo should automatically reload modules before
                      executing cells. If "lazy", marimo will mark cells
                      affected by module modifications as stale; if "autorun",
                      affected cells will be automatically re-run.
                    </FormDescription>
                    <FormControl>
                      <NativeSelect
                        data-testid="auto-reload-select"
                        onChange={(e) => field.onChange(e.target.value)}
                        value={override.value}
                        disabled={isWasmRuntime || override.isOverridden}
                        className="inline-flex mr-2"
                      >
                        {["off", "lazy", "autorun"].map((option) => (
                          <option value={option} key={option}>
                            {option}
                          </option>
                        ))}
                      </NativeSelect>
                    </FormControl>
                    <FormMessage />
                    <IsOverridden override={override} />
                  </FormItem>
                </div>
              )}
            />

            <OverriddenFormField
              control={form.control}
              name="runtime.reactive_tests"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>Autorun Unit Tests</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="reactive-test-checkbox"
                        checked={override.value}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                  </FormItem>
                  <IsOverridden override={override} />
                  <FormMessage />
                  <FormDescription>
                    Enable reactive pytest tests in notebook. When a cell
                    contains only test functions (test_*) and classes (Test_*),
                    marimo will automatically run them with pytest (requires
                    notebook restart).
                  </FormDescription>{" "}
                </div>
              )}
            />

            <FormDescription>
              Learn more about how marimo runs cells in the{" "}
              <ExternalLink href="https://docs.marimo.io/guides/reactivity/#configuring-how-marimo-runs-cells">
                docs
              </ExternalLink>
              .
            </FormDescription>
          </SettingGroup>
        );
      case "ai":
        return <AiConfig form={form} config={config} onSubmit={onSubmit} />;
      case "optionalDeps":
        return <OptionalFeatures />;
      case "labs":
        return (
          <SettingGroup title="Experimental features">
            <p className="text-sm text-muted-foreground mb-4">
              ⚠️ These features are experimental and may require restarting your
              notebook to take effect.
            </p>

            <OverriddenFormField
              control={form.control}
              name="experimental.async_scheduler"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>Async scheduler</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="async-scheduler-checkbox"
                        checked={override.value === true}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                  </FormItem>
                  <IsOverridden override={override} />
                  <FormDescription>
                    Let independent cells run while another cell awaits a result.
                    Synchronous code can still block the kernel. Restart the
                    kernel to apply changes.
                  </FormDescription>
                </div>
              )}
            />
            <OverriddenFormField
              control={form.control}
              name="experimental.debugger"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>Debugger</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="debugger-checkbox"
                        checked={override.value === true}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                  </FormItem>
                  <IsOverridden override={override} />
                  <FormDescription>
                    Enable the live debugger: a clickable breakpoint gutter,
                    current-line highlighting while a cell runs, and dropping
                    into <Kbd className="inline">pdb</Kbd> at breakpoints. This
                    change requires a page refresh to take effect.
                  </FormDescription>
                </div>
              )}
            />
            <OverriddenFormField
              control={form.control}
              name="experimental.line_timing"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <FormLabel>Line Timing</FormLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="line-timing-checkbox"
                        checked={override.value === true}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                  </FormItem>
                  <IsOverridden override={override} />
                  <FormDescription>
                    Highlight the line a cell is currently executing in green,
                    with an elapsed timer next to long-running lines. Adds
                    tracing overhead to every run while enabled. This change
                    requires a page refresh to take effect.
                  </FormDescription>
                </div>
              )}
            />
          </SettingGroup>
        );
    }
  };

  const configMessage = (
    <p className="text-muted-foreground">
      Run <Kbd className="inline">marimo config show</Kbd> in your terminal to
      show your current configuration and file location.
    </p>
  );

  return (
    <Form {...form}>
      <form
        ref={formElement}
        onChange={form.handleSubmit((values) => onSubmit(values))}
        className="user-config-form flex min-h-0 flex-1 text-sm overflow-hidden"
      >
        <Tabs
          value={activeCategory}
          onValueChange={(value) =>
            setActiveCategory(value as SettingCategoryId)
          }
          orientation={isWideLayout ? "vertical" : "horizontal"}
          className="flex min-h-0 min-w-0 flex-1 flex-col sm:flex-row"
        >
          <aside className="flex shrink-0 flex-col border-b bg-muted/20 p-3 sm:w-52 sm:overflow-y-auto sm:border-b-0 sm:border-r">
            <TabsList
              aria-label="Settings categories"
              className="max-h-none justify-start gap-1 overflow-x-auto rounded-none bg-transparent p-0 sm:flex-col sm:items-stretch"
            >
              {categories.map((category) => (
                <TabsTrigger
                  key={category.id}
                  value={category.id}
                  className="justify-start px-3 py-2 text-left font-normal hover:bg-muted/60 hover:text-foreground focus-visible:ring-inset focus-visible:ring-offset-0 data-[state=active]:bg-muted data-[state=active]:font-medium data-[state=active]:shadow-none"
                >
                  {category.label}
                </TabsTrigger>
              ))}
            </TabsList>
            <div className="mt-auto hidden pt-6 px-3 text-xs leading-relaxed text-muted-foreground sm:flex sm:flex-col sm:gap-3">
              {!isWasm() && configMessage}
              <div>
                <div>Version: {marimoVersion}</div>
                <div>Locale: {locale}</div>
              </div>
            </div>
          </aside>
          <TabsContent
            key={activeCategory}
            value={activeCategory}
            className="settings-content m-0 min-h-0 min-w-0 flex-1 overflow-auto p-5 sm:p-6"
          >
            {!canEdit && (
              <Banner kind="info">
                {isHome
                  ? "Open a notebook to edit configuration."
                  : "Configuration editing is currently unavailable."}
              </Banner>
            )}
            {saveError && (
              <Banner kind="danger">
                <div role="alert">Configuration was not saved: {saveError}</div>
              </Banner>
            )}
            <fieldset
              disabled={!canEdit}
              inert={!canEdit}
              className="flex min-w-0 flex-col gap-6"
            >
              {renderBody()}
            </fieldset>
          </TabsContent>
        </Tabs>
      </form>
    </Form>
  );
};
