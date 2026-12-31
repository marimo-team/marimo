/* Copyright 2026 Marimo. All rights reserved. */

import NodeChildProcess from "node:child_process";
import NodeFs from "node:fs";
import NodeOs from "node:os";
import NodePath from "node:path";
import { parseArgs } from "node:util";
import { generate, type OpenApiDocument } from "orval";

/** The last segment of a local `$ref`, such as `EditRequest`. */
export function refName(ref: string | undefined): string {
  const name = ref?.match(/^#\/components\/\w+\/(\w+)$/)?.[1];
  if (name === undefined) {
    throw new Error(`Unsupported reference: ${ref}`);
  }
  return name;
}

export async function generateSchemas(
  spec: OpenApiDocument,
  temporary: string,
): Promise<string> {
  const schemas = spec.components?.schemas;
  const output = NodePath.join(temporary, "protocol.ts");
  await generate({
    input: {
      target: { ...spec, paths: {}, components: { schemas } },
    },
    output: {
      target: NodePath.join(temporary, "operations.ts"),
      client: "zod",
      schemas: { path: output, type: "zod", mode: "single" },
      override: {
        header: false,
        zod: {
          version: 4,
          generateReusableSchemas: true,
          dateTimeOptions: { offset: true },
        },
      },
    },
  });
  let generated = NodeFs.readFileSync(output, "utf8");
  for (const [name, schema] of Object.entries(schemas ?? {})) {
    if (
      typeof schema === "object" &&
      "additionalProperties" in schema &&
      schema.additionalProperties === false
    ) {
      // Orval gives recursive records an explicit ZodType annotation.
      const declaration = new RegExp(
        `(export const ${name}(?:: zod\\.ZodType<\\w+>)? = zod\\s*\\.)object\\(`,
      );
      if (!declaration.test(generated)) {
        throw new Error(`Expected an object schema for ${name}`);
      }
      generated = generated.replace(declaration, "$1strictObject(");
    }
  }
  return generated;
}

interface BindingOptions {
  source: string;
  command: string;
  directory: string;
  prune?: boolean;
}

export async function generateBindings(
  { source, command, directory, prune }: BindingOptions,
  build: (temporary: string) => Promise<Map<string, string>>,
) {
  const { values } = parseArgs({
    options: {
      check: { type: "boolean", default: false },
      "output-dir": { type: "string" },
    },
  });
  const destination =
    values["output-dir"] ??
    NodePath.resolve(import.meta.dirname, "..", directory);
  const regenerate = `pnpm --dir packages/client ${command}`;
  const header = [
    "/* Copyright 2026 Marimo. All rights reserved. */",
    `// Generated from ${source}. Do not edit.`,
    `// Regenerate with: ${regenerate}`,
    "\n",
  ].join("\n");

  const temporary = NodeFs.mkdtempSync(
    NodePath.join(NodeOs.tmpdir(), "marimo-client-"),
  );
  try {
    const files = await build(temporary);
    const paths = [];
    for (const [name, content] of files) {
      const path = NodePath.join(temporary, name);
      NodeFs.writeFileSync(path, header + content);
      paths.push(path);
    }
    const root = NodePath.resolve(import.meta.dirname, "../../..");
    NodeChildProcess.execFileSync(
      NodePath.join(root, "node_modules/.bin/oxfmt"),
      ["--config", NodePath.join(root, ".oxfmtrc.json"), ...paths],
    );
    if (!values.check) {
      NodeFs.mkdirSync(destination, { recursive: true });
    }
    for (const path of paths) {
      const name = NodePath.basename(path);
      const target = NodePath.join(destination, name);
      if (!values.check) {
        NodeFs.copyFileSync(path, target);
      } else if (
        !NodeFs.existsSync(target) ||
        !NodeFs.readFileSync(path).equals(NodeFs.readFileSync(target))
      ) {
        throw new Error(`${name} is stale. Run ${regenerate}`);
      }
    }

    if (!prune) {
      return;
    }
    for (const name of NodeFs.readdirSync(destination)) {
      if (!name.endsWith(".ts") || files.has(name)) {
        continue;
      }
      const path = NodePath.join(destination, name);
      if (!NodeFs.readFileSync(path, "utf8").startsWith(header)) {
        continue;
      }
      if (values.check) {
        throw new Error(`Obsolete binding ${name}. Run ${regenerate}`);
      }
      NodeFs.unlinkSync(path);
    }
  } finally {
    NodeFs.rmSync(temporary, { recursive: true, force: true });
  }
}
