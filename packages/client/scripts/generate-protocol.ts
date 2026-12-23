/* Copyright 2026 Marimo. All rights reserved. */

import NodeFs from "node:fs";
import { isDeepStrictEqual } from "node:util";
import type { OpenApiDocument } from "orval";
import {
  generateBindings,
  generateSchemas,
  refName,
} from "./generate-schemas.ts";

const spec: OpenApiDocument = JSON.parse(NodeFs.readFileSync(0, "utf8"));

interface Parameter {
  name: string;
  in: "path" | "query" | "header";
  required?: boolean;
}

interface Response {
  content?: Record<
    string,
    { schema?: { $ref?: string; anyOf?: { $ref: string }[] } }
  >;
}

interface Operation {
  operationId: string;
  summary?: string;
  parameters?: Parameter[];
  requestBody?: {
    required?: boolean;
    content: Record<string, { schema: { $ref: string } }>;
  };
  responses: Record<string, Response>;
}

/**
 * Describe each operation as data for the client to call.
 *
 * Shapes the client cannot call yet are rejected, so a change to the
 * spec fails here instead of producing a wrong table.
 */
function operationsModule(spec: OpenApiDocument): string {
  const entries: string[] = [];
  const extensionMethods = new Map<string, string[]>();
  for (const [path, item] of Object.entries(spec.paths ?? {})) {
    for (const [method, value] of Object.entries(item ?? {})) {
      if (!["get", "post", "put", "patch", "delete"].includes(method)) {
        throw new Error(`Unsupported path item field ${method} on ${path}`);
      }
      const operation = value as Operation;
      const id = operation.operationId;
      if (id.startsWith("notebook.extensions.")) {
        const [, , group, name, ...extra] = id.split(".");
        if (!group || !name || extra.length > 0) {
          throw new Error(`Invalid notebook extension operation: ${id}`);
        }
        const methods = extensionMethods.get(group) ?? [];
        methods.push(`${JSON.stringify(name)}: bind(${JSON.stringify(id)})`);
        extensionMethods.set(group, methods);
      }
      const query: string[] = [];
      const headers: string[] = [];
      const pathNames: string[] = [];
      for (const parameter of operation.parameters ?? []) {
        const entry = `${JSON.stringify(parameter.name)}: ${parameter.required === true}`;
        if (parameter.in === "path") {
          pathNames.push(parameter.name);
        } else if (parameter.in === "query") {
          query.push(entry);
        } else {
          headers.push(entry);
        }
      }
      const placeholders = [...path.matchAll(/\{(\w+)\}/g)].map((m) => m[1]);
      if (placeholders.join() !== pathNames.join()) {
        throw new Error(`${id} parameters do not match ${path}`);
      }
      let body = "null";
      if (operation.requestBody !== undefined) {
        const json = operation.requestBody.content["application/json"];
        if (operation.requestBody.required !== true || json === undefined) {
          throw new Error(`${id} has an unsupported request body`);
        }
        body = `Protocol.${refName(json.schema.$ref)}`;
      }
      const responses: string[] = [];
      const problems: string[] = [];
      for (const [status, response] of Object.entries(operation.responses)) {
        const types = Object.keys(response.content ?? {});
        if (types.join() === "application/problem+json") {
          const schema = response.content?.["application/problem+json"]?.schema;
          const members = schema?.anyOf ?? [schema];
          problems.push(
            `${status}: [${members.map((member) => `Protocol.${refName(member?.$ref)}`).join(", ")}]`,
          );
        } else if (types.length === 0) {
          responses.push(`${status}: null`);
        } else if (types.join() === "text/event-stream") {
          responses.push(`${status}: "text/event-stream"`);
        } else if (types.join() === "application/json") {
          const schema = response.content?.["application/json"]?.schema;
          responses.push(`${status}: Protocol.${refName(schema?.$ref)}`);
        } else {
          throw new Error(`${id} ${status} has unsupported content ${types}`);
        }
      }
      entries.push(
        [
          operation.summary ? `/** ${operation.summary}. */` : "",
          `${JSON.stringify(id)}: {`,
          `method: ${JSON.stringify(method.toUpperCase())},`,
          `path: ${JSON.stringify(path)},`,
          `query: { ${query.join(", ")} },`,
          `headers: { ${headers.join(", ")} },`,
          `body: ${body},`,
          `responses: { ${responses.join(", ")} },`,
          `problems: { ${problems.join(", ")} },`,
          "},",
        ].join("\n"),
      );
    }
  }
  const groups = Array.from(
    extensionMethods,
    ([name, methods]) => `${JSON.stringify(name)}: { ${methods.join(", ")} }`,
  );
  return `import * as Protocol from "./protocol.ts";
import type { bindNotebookExtension } from "./request.ts";

/**
 * The host API's operations by id.
 *
 * Path parameters are the placeholders in \`path\`. \`query\` and \`headers\`
 * map each parameter to whether it is required. \`responses\` maps each
 * success status to its schema, \`null\` for no content, or an event stream.
 * \`problems\` maps each error status to the problems it can carry.
 */
export const operations = {
${entries.join("\n")}
} as const;

/** An operation id, such as \`notebook.edit\`. */
export type OperationId = keyof typeof operations;

export function notebookExtensions(bind: ReturnType<typeof bindNotebookExtension>) {
  return { ${groups.join(", ")} };
}
`;
}

async function protocolFiles(temporary: string) {
  const schemas = spec.components?.schemas;
  if (!schemas) {
    throw new Error("Host protocol has no component schemas");
  }
  let generated = await generateSchemas(spec, temporary);
  // OpenAPI represents any JSON value with {}, which Orval emits as unknown.
  generated = generated.replace(
    /^export const JsonValue = zod\.unknown\(\)/m,
    "export const JsonValue = zod.json()",
  );
  // Effect's generated Base64 pattern overflows the JS stack on large buffers.
  generated = generated.replace(
    /^export const Base64BufferRegExp = [^;]+;\s*export const Base64Buffer = [^;]+;/m,
    "export const Base64Buffer = zod.base64();",
  );
  // Brand IDs when decoding the records and removal messages that name them.
  for (const id of ["CellId", "RunId"]) {
    const scalar = new RegExp(
      `export (const ${id} = [\\s\\S]*?);\\s*export type ${id} = zod\\.input<typeof ${id}>;`,
    );
    if (!scalar.test(generated)) {
      throw new Error(`Expected a schema for ${id}`);
    }
    generated = generated.replace(
      scalar,
      `$1.brand("${id}");\ntype ${id} = zod.output<typeof ${id}>;\nexport type { ${id} };`,
    );
  }
  for (const [name, schema] of Object.entries(schemas)) {
    // Orval emits every dictionary key as a string, even when OpenAPI
    // specifies the CellId schema in propertyNames.
    if (typeof schema === "object" && "properties" in schema) {
      for (const [field, property] of Object.entries(schema.properties ?? {})) {
        if (
          typeof property === "object" &&
          "propertyNames" in property &&
          isDeepStrictEqual(property.propertyNames, schemas.CellId)
        ) {
          const keys = new RegExp(
            `(export const ${name} = [^;]*?"${field}": zod\\.record\\()zod\\.string\\(\\)`,
          );
          if (!keys.test(generated)) {
            throw new Error(`Expected CellId keys for ${name}.${field}`);
          }
          generated = generated.replace(keys, "$1CellId");
        }
      }
    }
    if (
      typeof schema === "object" &&
      "additionalProperties" in schema &&
      schema.additionalProperties === false
    ) {
      const declaration = new RegExp(
        `(export const ${name} = zod\\s*\\.)object\\(`,
      );
      if (!declaration.test(generated)) {
        throw new Error(`Expected an object schema for ${name}`);
      }
      generated = generated.replace(declaration, "$1strictObject(");
    }
  }
  if ("ProjectRemovedMessage" in schemas && !("RemovedMessage" in schemas)) {
    generated += `
/** The shared removal payload used by earlier clients. */
export const RemovedMessage = ProjectRemovedMessage.extend({ id: zod.string() });
export type RemovedMessage = zod.input<typeof RemovedMessage>;
export type RemovedMessageOutput = zod.output<typeof RemovedMessage>;
`;
  }
  return new Map([
    ["protocol.ts", generated],
    ["operations.ts", operationsModule(spec)],
  ]);
}

await generateBindings(
  {
    source: "packages/host-protocol",
    command: "codegen",
    directory: "src",
  },
  protocolFiles,
);
