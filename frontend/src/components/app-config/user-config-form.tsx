/* Copyright 2026 Marimo. All rights reserved. */

import { useMediaQuery } from "@uidotdev/usehooks";
import { atom, useAtom, useAtomValue, useSetAtom } from "jotai";
import {
  AlertTriangleIcon,
  ArrowUpRightIcon,
  ChevronRightIcon,
} from "lucide-react";
import React, { useEffect, useId, useRef, useState } from "react";
import { useLocale } from "react-aria";
import useEvent from "react-use-event-hook";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { type FieldPath, useForm } from "react-hook-form";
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
import {
  SettingSourceContext,
  type Source,
  sources,
  sourceNames,
  sourceConfig,
} from "./setting-source";
import {
  canEditConfigurationAtom,
  displayedConfigurationAtom,
} from "@/core/config/configuration";
import { dequal } from "dequal";
import { getAppWidths } from "@/core/config/widths";
import { marimoVersionAtom } from "@/core/meta/state";
import { TakeoverButton } from "../editor/viewer-banner";
import { kioskModeAtom, viewStateAtom } from "@/core/mode";
import { activeNotebookAtom } from "@/core/session/active-notebook";
import { useRequestClient } from "@/core/network/requests";
import { isWasm } from "@/core/wasm/utils";
import { useDebouncedCallback } from "@/hooks/useDebounce";
import { Banner } from "@/plugins/impl/common/error-banner";
import { THEMES } from "@/theme/useTheme";
import { arrayToggle } from "@/utils/arrays";
import { Paths } from "@/utils/paths";
import { autoPopulateModels } from "../ai/ai-utils";
import { keyboardShortcutsAtom } from "../editor/controls/keyboard-shortcuts";
import { Badge } from "../ui/badge";
import { Popover, PopoverContent, PopoverTrigger } from "../ui/popover";
import { ExternalLink } from "../ui/links";
import { Tooltip } from "../ui/tooltip";
import { AiConfig } from "./ai-config";
import { pendingConfigSavesAtom } from "./state";
import { formItemClasses, SettingGroup } from "./common";
import { DataForm } from "./data-form";
import { getDirtyConfigurationChanges } from "./get-configuration-changes";
import {
  ResetSetting,
  SettingLabel,
  OverriddenFormField,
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

const sourceHelp = {
  user: "These are your defaults for all notebooks. Project and notebook settings can override them.",
  project:
    "These settings override your user defaults for notebooks in this project. Individual notebooks can override them.",
  notebook:
    "These settings apply only to this notebook and override project and user settings. They travel with the file when you share it.",
} satisfies Record<Source, string>;

interface SettingTarget {
  name: string;
  top: number;
}

function findSetting(panel: HTMLElement, name: string) {
  return [...panel.querySelectorAll<HTMLElement>("[data-setting]")].find(
    (item) => item.dataset.setting === name,
  );
}

export const UserConfigForm = ({
  initialSource = "user",
  children,
}: {
  initialSource?: Source;
  children?: React.ReactNode;
}) => {
  const notebook = useAtomValue(activeNotebookAtom);
  const record = useAtomValue(displayedConfigurationAtom);
  const [selection, select] = useState<{
    source: Source;
    target?: SettingTarget;
    notebook?: string;
  }>({ source: initialSource, notebook: notebook?.id });
  const source =
    selection.notebook === notebook?.id &&
    record?.sources.some((item) => item.id === selection.source)
      ? selection.source
      : "user";
  return (
    <ConfigurationEditor
      key={JSON.stringify([notebook?.id, source])}
      title={children}
      source={source}
      target={selection.target}
      select={(next, target) =>
        select({ source: next, target, notebook: notebook?.id })
      }
    />
  );
};

const ConfigurationEditor = ({
  title,
  source,
  target,
  select,
}: {
  title?: React.ReactNode;
  source: Source;
  target?: SettingTarget;
  select: (source: Source, target?: SettingTarget) => void;
}) => {
  const [effective] = useUserConfig();
  const record = useAtomValue(displayedConfigurationAtom);
  const config = React.useMemo(
    () => (record ? sourceConfig(record, source, effective) : effective),
    [effective, record, source],
  );
  const canEdit =
    useAtomValue(canEditConfigurationAtom) &&
    Boolean(
      record?.sources.some((item) => item.id === source && item.writable),
    );
  const pending = useRef<Promise<boolean>>(Promise.resolve(true));
  const [saveError, setSaveError] = useState<string | null>(null);
  const isWideLayout = useMediaQuery("(min-width: 640px)");
  const [acceptOnEnter, setAcceptOnEnter] = useAtom(
    acceptCompletionOnEnterAtom,
  );
  const content = useRef<HTMLDivElement>(null);
  const setKeyboardShortcutsOpen = useSetAtom(keyboardShortcutsAtom);
  const [activeCategory, setActiveCategory] = useAtom(
    activeUserConfigCategoryAtom,
  );

  let capabilities = useAtomValue(capabilitiesAtom);
  const isViewer = useAtomValue(kioskModeAtom);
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
    for (const change of changes) {
      if (
        change.path.join(".") === "display.custom_css" &&
        Array.isArray(change.value)
      ) {
        change.value = change.value.filter((path) => path !== "");
      }
    }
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
    await saveUserConfig(changes, source);
    setSaveError(null);
    if (dequal(form.getValues(), submitted)) {
      form.reset(form.getValues());
    }
  };
  const track = (save: Promise<unknown>) => {
    setPendingConfigSaves((count) => count + 1);
    pending.current = save
      .then(
        () => true,
        (error: unknown) => {
          setSaveError(error instanceof Error ? error.message : String(error));
          return false;
        },
      )
      .finally(() => setPendingConfigSaves((count) => count - 1));
    return pending.current;
  };
  const onSubmit = useDebouncedCallback((values: UserConfig) => {
    void track(onSubmitNotDebounced(values));
  }, FORM_DEBOUNCE);

  useEffect(() => () => onSubmit.cancel(), [onSubmit]);
  React.useLayoutEffect(() => {
    const panel = content.current;
    if (!target || !panel) {
      return;
    }
    const row = findSetting(panel, target.name);
    if (row) {
      panel.scrollTop += row.getBoundingClientRect().top - target.top;
      row.focus({ preventScroll: true });
    }
  }, [target]);

  const navigate = useEvent(async (next: Source, name?: string) => {
    if (next === source) {
      return;
    }
    const row =
      name && content.current ? findSetting(content.current, name) : undefined;
    const destination =
      name && row ? { name, top: row.getBoundingClientRect().top } : undefined;
    onSubmit.flush();
    if (!canEdit || (await pending.current)) {
      select(next, destination);
    }
  });
  const reset = useEvent(async (name: FieldPath<UserConfig>) => {
    onSubmit.flush();
    await pending.current;
    if (
      await track(
        saveUserConfig([{ path: name.split("."), unset: true }], source),
      )
    ) {
      setSaveError(null);
      form.resetField(name);
    }
  });
  const editor = React.useMemo(
    () => ({ source, navigate, reset }),
    [source, navigate, reset],
  );

  const isWasmRuntime = isWasm();
  const autosave = form.watch("save.autosave");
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
                    <SettingLabel override={override}>Autosave</SettingLabel>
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
                    <ResetSetting override={override} />
                    <FormDescription>
                      Automatically save changes to the notebook.
                    </FormDescription>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="save.autosave_delay"
                render={({ field, override }) => {
                  return (
                    <FormItem className={formItemClasses}>
                      <SettingLabel override={override}>
                        Autosave delay (seconds)
                      </SettingLabel>
                      <FormDescription>
                        Time to wait after the last change before saving.
                      </FormDescription>
                      <FormControl>
                        <NumberField
                          aria-label="Autosave delay"
                          data-testid="autosave-delay-input"
                          className="m-0 w-24"
                          isDisabled={
                            autosave !== "after_delay" || override.isOverridden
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
                      <ResetSetting override={override} />
                      <FormMessage />
                    </FormItem>
                  );
                }}
              />
              {/* auto_download is a runtime setting in the backend, but it makes
               * more sense as an autosave setting. */}
              <OverriddenFormField
                control={form.control}
                name="runtime.auto_download"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col gap-y-1">
                    <FormItem className={formItemClasses}>
                      <SettingLabel override={override}>
                        Save cell outputs as
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                    <SettingLabel override={override}>
                      Format on save
                    </SettingLabel>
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
                    <ResetSetting override={override} />
                    <FormDescription>
                      Automatically format code when saving the notebook.
                    </FormDescription>
                    <FormMessage />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="formatting.line_length"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <SettingLabel override={override}>
                        Line length
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                        <SettingLabel override={override}>
                          Infer types on save
                        </SettingLabel>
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
                        <ResetSetting override={override} />
                        <FormMessage />
                      </FormItem>
                    </div>
                  )}
                />
              )}
            </SettingGroup>
            {source !== "notebook" && (
              <SettingGroup title="Autocomplete">
                <OverriddenFormField
                  control={form.control}
                  name="completion.activate_on_typing"
                  render={({ field, override }) => (
                    <div className="settings-field flex flex-col space-y-1">
                      <FormItem className={formItemClasses}>
                        <SettingLabel override={override}>
                          Autocomplete
                        </SettingLabel>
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
                        <ResetSetting override={override} />
                        <FormMessage />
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
                {source === "user" && (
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
                      When unchecked, pressing{" "}
                      <Kbd className="inline">Enter</Kbd> inserts a new line
                      instead of accepting an autocomplete suggestion. Use{" "}
                      <Kbd className="inline">Tab</Kbd> to accept suggestions.
                    </FormDescription>
                  </div>
                )}{" "}
                <OverriddenFormField
                  control={form.control}
                  name="completion.signature_hint_on_typing"
                  render={({ field, override }) => (
                    <div className="settings-field flex flex-col space-y-1">
                      <FormItem className={formItemClasses}>
                        <SettingLabel override={override}>
                          Signature hints
                        </SettingLabel>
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
                        <ResetSetting override={override} />
                        <FormMessage />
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
                        <SettingLabel override={override}>
                          Auto-close pairs
                        </SettingLabel>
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
                        <ResetSetting override={override} />
                        <FormMessage />
                      </FormItem>
                      <FormDescription>
                        Automatically insert closing brackets{" "}
                        <code className="text-xs">{"()"}</code>,{" "}
                        <code className="text-xs">{"[]"}</code>,{" "}
                        <code className="text-xs">{"{}"}</code>, and quotes{" "}
                        <code className="text-xs">{`""`}</code>,{" "}
                        <code className="text-xs">{`''`}</code> when opening
                        one.
                      </FormDescription>
                    </div>
                  )}
                />
              </SettingGroup>
            )}{" "}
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
                      <SettingLabel override={override}>Keymap</SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>
                        Destructive delete
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        Python Language Server (
                        <ExternalLink href="https://github.com/python-lsp/python-lsp-server">
                          docs
                        </ExternalLink>
                        )
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        basedpyright (
                        <ExternalLink href="https://github.com/DetachHead/basedpyright">
                          docs
                        </ExternalLink>
                        )
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        Pyrefly (
                        <ExternalLink href="https://github.com/facebook/pyrefly">
                          docs
                        </ExternalLink>
                        )
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>
                        <Badge variant="defaultOutline" className="mr-2">
                          Beta
                        </Badge>
                        ty (
                        <ExternalLink href="https://github.com/astral-sh/ty">
                          docs
                        </ExternalLink>
                        )
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                    <SettingLabel override={override}>
                      <Badge variant="defaultOutline" className="mr-2">
                        Beta
                      </Badge>
                      Diagnostics
                    </SettingLabel>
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
                    <ResetSetting override={override} />
                    <FormMessage />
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
                name="display.notebook_width"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <SettingLabel override={override}>
                        Notebook width
                      </SettingLabel>
                      <FormDescription>
                        Set the width of the notebook.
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>Theme</SettingLabel>
                      <FormDescription>
                        Choose the color theme for the notebook.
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
                      <ResetSetting override={override} />
                      <FormMessage />
                    </FormItem>
                  </div>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.code_editor_font_size"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <SettingLabel override={override}>
                      Code editor font size (px)
                    </SettingLabel>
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
                    <ResetSetting override={override} />
                    <FormMessage />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.locale"
                render={({ field, override }) => (
                  <div className="settings-field flex flex-col space-y-1">
                    <FormItem className={formItemClasses}>
                      <SettingLabel override={override}>Locale</SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>
                        Reference highlighting
                      </SettingLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="reference-highlighting-checkbox"
                          checked={override.value}
                          disabled={override.isOverridden}
                          onCheckedChange={field.onChange}
                        />
                      </FormControl>
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>Code lens</SettingLabel>
                      <FormControl>
                        <Checkbox
                          data-testid="code-lens-checkbox"
                          checked={override.value}
                          disabled={override.isOverridden}
                          onCheckedChange={field.onChange}
                        />
                      </FormControl>
                      <ResetSetting override={override} />
                      <FormMessage />
                    </FormItem>

                    <FormDescription>
                      Shows inline icons in cell editors for datasources and
                      storage buckets.
                    </FormDescription>
                  </div>
                )}
              />
            </SettingGroup>
            <SettingGroup title="Custom styling">
              <OverriddenFormField
                control={form.control}
                name="display.custom_css"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <SettingLabel override={override}>Custom CSS</SettingLabel>
                    <FormDescription>
                      Enter one stylesheet path per line. Reload the session to
                      apply changes.
                    </FormDescription>
                    <FormControl>
                      <Textarea
                        rows={2}
                        placeholder="custom.css"
                        disabled={override.isOverridden}
                        value={override.value?.join("\n") ?? ""}
                        onChange={(event) =>
                          field.onChange(
                            event.target.value
                              ? event.target.value.split("\n")
                              : [],
                          )
                        }
                      />
                    </FormControl>
                    <ResetSetting override={override} />
                  </FormItem>
                )}
              />
              <OverriddenFormField
                control={form.control}
                name="display.html_head_file"
                render={({ field, override }) => (
                  <FormItem className={formItemClasses}>
                    <SettingLabel override={override}>HTML head</SettingLabel>
                    <FormDescription>
                      Path to an HTML file to include in the page head. Reload
                      the session to apply changes.
                    </FormDescription>
                    <FormControl>
                      <Input
                        placeholder="head.html"
                        disabled={override.isOverridden}
                        value={override.value ?? ""}
                        onChange={field.onChange}
                      />
                    </FormControl>
                    <ResetSetting override={override} />
                  </FormItem>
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
                      <SettingLabel override={override}>
                        Cell output area
                      </SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                      <SettingLabel override={override}>Manager</SettingLabel>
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
                      <ResetSetting override={override} />
                      <FormMessage />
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
                    <SettingLabel override={override}>
                      Autorun on startup
                    </SettingLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="auto-instantiate-checkbox"
                        disabled={field.disabled || override.isOverridden}
                        checked={override.value}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                    <ResetSetting override={override} />
                    <FormMessage />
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
                    <SettingLabel override={override}>
                      On cell change
                    </SettingLabel>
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
                    <ResetSetting override={override} />
                    <FormMessage />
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
                    <SettingLabel override={override}>
                      On module change
                    </SettingLabel>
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
                    <ResetSetting override={override} />
                    <FormMessage />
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
                    <SettingLabel override={override}>
                      Autorun Unit Tests
                    </SettingLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="reactive-test-checkbox"
                        checked={override.value}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                    <ResetSetting override={override} />
                  </FormItem>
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
        if (source === "notebook") {
          return (
            <p>
              Notebook settings are saved in the notebook file. To avoid sharing
              API keys with the notebook, the editor only lets you configure AI
              in User or Project settings. Keep private API keys in User
              settings.
            </p>
          );
        }
        return (
          <>
            {source === "project" && (
              <Banner kind="info">
                Project settings are written to the project file. Keep private
                API keys in User settings.
              </Banner>
            )}
            <AiConfig form={form} config={config} onSubmit={onSubmit} />
          </>
        );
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
              name="experimental.debugger"
              render={({ field, override }) => (
                <div className="settings-field flex flex-col gap-y-1">
                  <FormItem className={formItemClasses}>
                    <SettingLabel override={override}>Debugger</SettingLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="debugger-checkbox"
                        checked={override.value === true}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                    <ResetSetting override={override} />
                  </FormItem>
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
                    <SettingLabel override={override}>Line Timing</SettingLabel>
                    <FormControl>
                      <Checkbox
                        data-testid="line-timing-checkbox"
                        checked={override.value === true}
                        disabled={override.isOverridden}
                        onCheckedChange={field.onChange}
                      />
                    </FormControl>
                    <ResetSetting override={override} />
                  </FormItem>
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

  const sourceLabel = record?.sources.find((item) => item.id === source)?.label;
  const sourceFile = Paths.basename(sourceLabel ?? "");
  const sourceDirectory = sourceLabel?.slice(0, -sourceFile.length);
  const sourceTabs = record && (
    <Tabs
      value={source}
      onValueChange={(value) => void navigate(value as Source)}
      className="-mb-px min-w-0 self-end"
    >
      <TabsList
        aria-label="Settings source"
        aria-description="Settings on the right override those on the left"
        className="flex max-w-full justify-start gap-0 overflow-x-auto rounded-none bg-transparent px-2 py-0 sm:gap-1"
      >
        {sources
          .filter((id) => record.sources.some((item) => item.id === id))
          .map((id, index) => (
            <React.Fragment key={id}>
              {index > 0 && (
                <span
                  aria-hidden="true"
                  title="Settings on the right override those on the left"
                >
                  <ChevronRightIcon className="size-3 text-muted-foreground sm:size-4" />
                </span>
              )}
              <TabsTrigger
                value={id}
                className="settings-source-tab relative h-8 shrink-0 rounded-none rounded-t-lg px-1 py-0 text-xs transition-colors focus-visible:ring-inset focus-visible:ring-offset-0 sm:min-w-20 sm:px-3 sm:text-sm data-[state=active]:shadow-none data-[state=inactive]:hover:bg-muted data-[state=inactive]:hover:text-foreground"
              >
                {sourceNames[id]}
              </TabsTrigger>
            </React.Fragment>
          ))}
      </TabsList>
    </Tabs>
  );

  return (
    <SettingSourceContext.Provider value={editor}>
      {(title || sourceTabs) && (
        <div className="flex h-10 shrink-0 items-center justify-between gap-1 border-b bg-muted/70 pl-3 pr-10 sm:pl-6 sm:pr-14">
          {title}
          {sourceTabs}
        </div>
      )}
      <Form {...form}>
        <form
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
              <div className="mt-auto hidden px-3 pt-6 text-xs text-muted-foreground sm:block">
                <div className="mb-2 flex flex-col items-start gap-2">
                  <ExternalLink href="https://docs.marimo.io/guides/configuration/">
                    <span className="whitespace-nowrap text-sm">
                      Configuration guide
                      <ArrowUpRightIcon
                        className="ml-0.5 inline size-3"
                        aria-hidden={true}
                      />
                    </span>
                    <span className="sr-only"> (opens in a new tab)</span>
                  </ExternalLink>
                  {!isWasmRuntime && (
                    <code className="whitespace-nowrap rounded border border-foreground/15 bg-muted px-1 py-0.5 font-mono text-foreground">
                      marimo config show
                    </code>
                  )}
                </div>
                marimo {marimoVersion} · {locale}
              </div>
            </aside>
            <div className="flex min-h-0 min-w-0 flex-1 flex-col">
              {sourceLabel && (
                <div className="grid max-h-[40%] shrink-0 grid-cols-[auto_minmax(0,1fr)] items-start gap-x-2 overflow-y-auto border-b px-5 py-2.5 text-sm leading-5 sm:px-6">
                  <Popover>
                    <PopoverTrigger asChild={true}>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="-m-0.5 h-6 w-6 rounded-full border-0 bg-muted p-0 text-muted-foreground hover:bg-muted-foreground/20 hover:text-foreground hover:shadow-none data-[state=open]:bg-muted-foreground/20 data-[state=open]:text-foreground"
                        aria-label={`About ${source} settings`}
                      >
                        <span
                          aria-hidden="true"
                          className="inline-flex size-3.5 items-center justify-center rounded-full border border-muted-foreground/50"
                        >
                          <svg
                            className="size-3"
                            viewBox="0 0 12 12"
                            fill="currentColor"
                          >
                            <circle cx="6" cy="3" r="0.8" />
                            <rect
                              x="5.4"
                              y="5.5"
                              width="1.2"
                              height="4"
                              rx="0.6"
                            />
                          </svg>
                        </span>
                      </Button>
                    </PopoverTrigger>
                    <PopoverContent
                      align="start"
                      aria-label={`About ${source} settings`}
                      className="text-sm"
                    >
                      <div className="mb-1 font-semibold">
                        {sourceNames[source]} settings
                      </div>
                      <p>{sourceHelp[source]}</p>
                    </PopoverContent>
                  </Popover>
                  <div
                    className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1"
                    title={sourceLabel}
                  >
                    <code className="wrap-anywhere font-medium">
                      <span className="sr-only">Source </span>
                      {sourceFile}
                    </code>
                    {sourceDirectory && (
                      <code className="ml-auto wrap-anywhere text-right text-muted-foreground">
                        {sourceDirectory}
                      </code>
                    )}
                  </div>
                </div>
              )}
              <TabsContent
                ref={content}
                key={activeCategory}
                value={activeCategory}
                className="settings-content m-0 min-h-0 min-w-0 flex-1 overflow-auto p-5 sm:p-6"
              >
                {isViewer ? (
                  <Banner
                    kind="info"
                    className="mb-4 flex flex-wrap items-center gap-2"
                  >
                    Settings are read-only in this tab.
                    <TakeoverButton />
                  </Banner>
                ) : (
                  !canEdit && (
                    <Banner kind="info">
                      {isHome
                        ? "Open a notebook to edit configuration."
                        : "Configuration editing is currently unavailable."}
                    </Banner>
                  )
                )}
                {saveError && (
                  <Banner kind="danger">
                    <div role="alert">
                      Configuration was not saved: {saveError}
                    </div>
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
            </div>
          </Tabs>
        </form>
      </Form>
    </SettingSourceContext.Provider>
  );
};
