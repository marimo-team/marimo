/* Copyright 2026 Marimo. All rights reserved. */
import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect, useId, useRef } from "react";
import { useForm } from "react-hook-form";
import type { z } from "zod";
import {
  Form,
  FormControl,
  FormDescription,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from "@/components/ui/form";
import { useAppConfig } from "@/core/config/config";
import { getAppWidths } from "@/core/config/widths";
import { useRequestClient } from "@/core/network/requests";
import { useDebouncedCallback } from "@/hooks/useDebounce";
import { arrayToggle } from "@/utils/arrays";
import {
  type AppConfig,
  AppConfigSchema,
  AppTitleSchema,
} from "../../core/config/config-schema";
import { Checkbox } from "../ui/checkbox";
import { Input } from "../ui/input";
import { Kbd } from "../ui/kbd";
import { ExternalLink } from "../ui/links";
import { NativeSelect } from "../ui/native-select";
import { toast } from "../ui/use-toast";
import {
  SettingDescription,
  SettingTitle,
  SQL_OUTPUT_SELECT_OPTIONS,
} from "./common";

const FORM_DEBOUNCE = 100; // ms;

export const AppConfigForm: React.FC = () => {
  const config = useAppConfig();
  const { saveAppConfig } = useRequestClient();
  const htmlCheckboxId = useId();
  const ipynbCheckboxId = useId();

  // Create form
  const form = useForm({
    resolver: zodResolver(
      AppConfigSchema as unknown as z.ZodType<unknown, AppConfig>,
    ),
    defaultValues: config,
  });

  const editedFields = useRef(new Set<string>());
  useEffect(() => {
    const subscription = form.watch((_values, { name }) => {
      if (name) {
        editedFields.current.add(name);
      }
    });
    return () => subscription.unsubscribe();
  }, [form]);

  // The host document carries the saved config back.
  const onSubmit = async (values: AppConfig) => {
    const edited = Object.fromEntries(
      Object.entries(values).filter(([key]) => editedFields.current.has(key)),
    );
    await saveAppConfig({ config: edited });
  };

  const debouncedSubmit = useDebouncedCallback((v: AppConfig) => {
    // The request client reports a failed save, so nothing is left to handle.
    onSubmit(v).catch(() => undefined);
  }, FORM_DEBOUNCE);

  // When width is changed, dispatch a resize event so widgets know to resize
  useEffect(() => {
    window.dispatchEvent(new Event("resize"));
  }, [config.width]);

  return (
    <Form {...form}>
      <form
        onChange={form.handleSubmit(debouncedSubmit)}
        className="flex flex-col gap-6"
      >
        <div>
          <SettingTitle>Notebook Settings</SettingTitle>
          <SettingDescription>
            Configure how your notebook or application looks and behaves.
          </SettingDescription>
        </div>

        <div className="grid grid-cols-2 gap-x-8 gap-y-4">
          <SettingSection title="Display">
            <FormField
              control={form.control}
              name="width"
              render={({ field }) => (
                <FormItem
                  className={"flex flex-row items-center space-x-1 space-y-0"}
                >
                  <FormLabel>Width</FormLabel>
                  <FormControl>
                    <NativeSelect
                      data-testid="app-width-select"
                      onChange={(e) => field.onChange(e.target.value)}
                      value={field.value}
                      disabled={field.disabled}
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
                </FormItem>
              )}
            />
            <FormField
              control={form.control}
              name="app_title"
              render={({ field }) => (
                <div className="flex flex-col gap-y-1">
                  <FormItem className="flex flex-row items-center space-x-1 space-y-0">
                    <FormLabel>App title</FormLabel>
                    <FormControl>
                      <Input
                        {...field}
                        value={field.value ?? ""}
                        onChange={(e) => {
                          field.onChange(e.target.value);
                          if (
                            AppTitleSchema.safeParse(e.target.value).success
                          ) {
                            document.title = e.target.value;
                          }
                        }}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                  <FormDescription>
                    The application title is put in the title tag in the HTML
                    code and typically displayed in the title bar of the browser
                    window.
                  </FormDescription>
                </div>
              )}
            />
          </SettingSection>

          <SettingSection title="Custom Files">
            <FormField
              control={form.control}
              name="css_file"
              render={({ field }) => (
                <div className="flex flex-col gap-y-1">
                  <FormItem className="flex flex-row items-center space-x-1 space-y-0">
                    <FormLabel className="shrink-0">Custom CSS</FormLabel>
                    <FormControl>
                      <Input
                        {...field}
                        value={field.value ?? ""}
                        placeholder="custom.css"
                        onChange={(e) => {
                          field.onChange(e.target.value);
                          if (
                            AppTitleSchema.safeParse(e.target.value).success
                          ) {
                            document.title = e.target.value;
                          }
                        }}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                  <FormDescription>
                    A filepath to a custom css file to be injected into the
                    notebook.
                  </FormDescription>
                </div>
              )}
            />
            <FormField
              control={form.control}
              name="html_head_file"
              render={({ field }) => (
                <div className="flex flex-col gap-y-1">
                  <FormItem className="flex flex-row items-center space-x-1 space-y-0">
                    <FormLabel className="shrink-0">HTML Head</FormLabel>
                    <FormControl>
                      <Input
                        {...field}
                        value={field.value ?? ""}
                        placeholder="head.html"
                        onChange={(e) => {
                          field.onChange(e.target.value);
                        }}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                  <FormDescription>
                    A filepath to an HTML file to be injected into the{" "}
                    <Kbd className="inline">{"<head/>"}</Kbd> section of the
                    notebook. Use this to add analytics, custom fonts, meta
                    tags, or external scripts.
                  </FormDescription>
                </div>
              )}
            />
          </SettingSection>

          <SettingSection title="Data">
            <FormField
              control={form.control}
              name="sql_output"
              render={({ field }) => (
                <div className="flex flex-col gap-y-1">
                  <FormItem
                    className={"flex flex-row items-center space-x-1 space-y-0"}
                  >
                    <FormLabel>SQL Output Type</FormLabel>
                    <FormControl>
                      <NativeSelect
                        data-testid="sql-output-select"
                        onChange={(e) => {
                          field.onChange(e.target.value);
                          toast({
                            title: "Kernel Restart Required",
                            description:
                              "This change requires a kernel restart to take effect.",
                          });
                        }}
                        value={field.value}
                        disabled={field.disabled}
                        className="inline-flex mr-2"
                      >
                        {SQL_OUTPUT_SELECT_OPTIONS.map((option) => (
                          <option value={option.value} key={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </NativeSelect>
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                  <FormDescription>
                    The Python type returned by a SQL cell. For best performance
                    with large datasets, we recommend using{" "}
                    <Kbd className="inline">native</Kbd>. See the{" "}
                    <ExternalLink href="https://docs.marimo.io/guides/working_with_data/sql">
                      SQL guide
                    </ExternalLink>{" "}
                    for more information.
                  </FormDescription>
                </div>
              )}
            />
          </SettingSection>

          <SettingSection title="Exporting outputs">
            <FormField
              control={form.control}
              name="auto_download"
              render={({ field }) => (
                <div className="flex flex-col gap-y-1">
                  <FormItem className="flex flex-col gap-2">
                    <FormControl>
                      <div className="flex gap-4">
                        <div className="flex items-center space-x-2">
                          <Checkbox
                            id={htmlCheckboxId}
                            data-testid="html-checkbox"
                            checked={field.value.includes("html")}
                            onCheckedChange={() => {
                              field.onChange(arrayToggle(field.value, "html"));
                            }}
                          />
                          <FormLabel htmlFor={htmlCheckboxId}>HTML</FormLabel>
                        </div>
                        <div className="flex items-center space-x-2">
                          <Checkbox
                            id={ipynbCheckboxId}
                            data-testid="ipynb-checkbox"
                            checked={field.value.includes("ipynb")}
                            onCheckedChange={() => {
                              field.onChange(arrayToggle(field.value, "ipynb"));
                            }}
                          />
                          <FormLabel htmlFor={ipynbCheckboxId}>IPYNB</FormLabel>
                        </div>
                      </div>
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                  <FormDescription>
                    When enabled, marimo will periodically save this notebook in
                    your selected formats (HTML, IPYNB) to a folder named{" "}
                    <Kbd className="inline">__marimo__</Kbd> next to your
                    notebook file.
                  </FormDescription>
                </div>
              )}
            />
          </SettingSection>
        </div>
      </form>
    </Form>
  );
};

const SettingSection = ({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) => {
  return (
    <div className="flex flex-col gap-y-2">
      <h3 className="text-base font-semibold mb-1">{title}</h3>
      {children}
    </div>
  );
};
