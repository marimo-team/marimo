/* Copyright 2026 Marimo. All rights reserved. */

import NodeFs from "node:fs";
import NodePath from "node:path";
import type { OpenApiDocument } from "orval";
import {
  generateBindings,
  generateSchemas,
  refName,
} from "./generate-schemas.ts";

interface WidgetContract {
  id: string;
  config: { $ref: string };
  state: { $ref: string };
  $defs: NonNullable<OpenApiDocument["components"]>["schemas"];
}

const contracts: Record<string, WidgetContract> = JSON.parse(
  NodeFs.readFileSync(0, "utf8"),
  (key, value) =>
    key === "$ref"
      ? value.replace(/^#\/\$defs\//, "#/components/schemas/")
      : value,
);

async function widgetModule(
  name: string,
  contract: WidgetContract,
  temporary: string,
) {
  function schemaName(ref: string): string {
    const type = refName(ref);
    if (!contract.$defs?.[type]) {
      throw new Error(`Unknown widget schema: ${ref}`);
    }
    return type;
  }

  const schemas = await generateSchemas(
    {
      openapi: "3.1.0",
      info: { title: contract.id, version: "1" },
      paths: {},
      components: { schemas: contract.$defs },
    },
    temporary,
  );
  return `${schemas}
export const ${name} = {
  id: ${JSON.stringify(contract.id)},
  config: ${schemaName(contract.config.$ref)},
  state: ${schemaName(contract.state.$ref)},
} as const;
`;
}

async function widgetFiles(temporary: string) {
  const files = new Map<string, string>();
  const reexports = [];
  for (const [name, contract] of Object.entries(contracts)) {
    const slug = name.replace(/([a-z0-9])([A-Z])/g, "$1-$2").toLowerCase();
    const output = `${slug}.ts`;
    if (!/^[A-Z]\w*$/.test(name) || slug === "index" || files.has(output)) {
      throw new Error(`Invalid or duplicate widget name: ${name}`);
    }
    const content = await widgetModule(
      name,
      contract,
      NodePath.join(temporary, slug),
    );
    files.set(output, content);
    reexports.push(`export * from "./${slug}.ts";`);
  }
  files.set("index.ts", reexports.join("\n"));
  return files;
}

await generateBindings(
  {
    source: "marimo/_plugins/ui/_contracts",
    command: "codegen:widgets",
    directory: "src/widgets",
    prune: true,
  },
  widgetFiles,
);
