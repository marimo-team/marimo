/* Copyright 2026 Marimo. All rights reserved. */

import NodeFs from "node:fs";
import NodePath from "node:path";
import type { OpenApiDocument } from "orval";
import ts from "typescript";
import {
  generateBindings,
  generateSchemas,
  refName,
} from "./generate-schemas.ts";

interface Documentation {
  summary?: string;
  description?: string;
}

interface WidgetContract extends Documentation {
  id: string;
  config: { $ref: string };
  state: { $ref: string };
  messages?: { $ref: string };
  rpcs: Record<
    string,
    Documentation & {
      args: { $ref: string };
      result: { $ref: string } | { type: "null" };
    }
  >;
  $defs: NonNullable<OpenApiDocument["components"]>["schemas"];
}

function jsDoc({ summary, description }: Documentation): string {
  const text = [summary, description]
    .filter(Boolean)
    .join("\n\n")
    .replaceAll("*/", "*\\/");
  if (!text) {
    return "";
  }
  return text.includes("\n")
    ? `/**\n * ${text.replaceAll("\n", "\n * ")}\n */\n`
    : `/** ${text} */\n`;
}

function documentSchemas(source: string, definitions: WidgetContract["$defs"]) {
  const file = ts.createSourceFile(
    "widgets.ts",
    source,
    ts.ScriptTarget.Latest,
    true,
  );
  return file.statements
    .map((statement) => {
      const original = statement.getFullText();
      if (
        ts.isTypeAliasDeclaration(statement) &&
        statement.name.text.endsWith("Output")
      ) {
        const schema =
          definitions?.[statement.name.text.replace(/Output$/, "")];
        if (typeof schema === "object" && schema.description) {
          return `\n${jsDoc(schema)}${statement.getText()}`;
        }
      }
      if (!ts.isVariableStatement(statement)) {
        return original;
      }
      const declaration = statement.declarationList.declarations[0];
      const name = declaration.name.getText();
      const schema = definitions?.[name];
      if (typeof schema !== "object") {
        return original;
      }
      const docs = jsDoc(schema);
      const properties = "properties" in schema && schema.properties;
      if (
        !properties ||
        !Object.values(properties).some(
          (field) => typeof field === "object" && field.description,
        )
      ) {
        return docs ? `\n\n${docs}${statement.getText()}` : original;
      }
      const { initializer } = declaration;
      const shape = initializer && findShape(initializer);
      if (!initializer || !shape) {
        throw new Error(`Cannot document fields of ${name}`);
      }
      const fields = shape.properties.map((field) => {
        if (
          !ts.isPropertyAssignment(field) ||
          ts.isComputedPropertyName(field.name)
        ) {
          throw new Error(`Unexpected field in ${name}: ${field.getText()}`);
        }
        const property = properties[field.name.text];
        return (
          (typeof property === "object" ? jsDoc(property) : "") +
          field.getText()
        );
      });
      // TypeScript drops field comments from inferred inline Zod shapes in .d.ts files.
      const binding = `${name}Shape`;
      const type =
        declaration.type?.getText() ?? `zod.ZodObject<typeof ${binding}>`;
      const schemaCode = initializer
        .getText()
        .replace(shape.getText(), binding);
      return `

const ${binding} = {
${fields.join(",\n")}
};

${docs}export const ${name}: ${type} = ${schemaCode};`;
    })
    .join("");
}

function findShape(expr: ts.Expression) {
  while (
    ts.isCallExpression(expr) &&
    ts.isPropertyAccessExpression(expr.expression)
  ) {
    const [arg] = expr.arguments;
    if (
      (expr.expression.getText() === "zod.object" ||
        expr.expression.getText() === "zod.strictObject") &&
      arg &&
      ts.isObjectLiteralExpression(arg)
    ) {
      return arg;
    }
    expr = expr.expression.expression;
  }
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

  const generated = await generateSchemas(
    {
      openapi: "3.1.0",
      info: { title: contract.id, version: "1" },
      paths: {},
      components: { schemas: contract.$defs },
    },
    temporary,
  );
  const schemas = generated
    // Named JSON values can contain arbitrary nested parts.
    .replaceAll(
      /^export const (\w+JsonValue) = zod\.unknown\(\)/gm,
      "export const $1 = zod.json()",
    )
    // Orval pins recursive schemas to ZodType<T>, whose input defaults to unknown.
    .replaceAll(/: zod\.ZodType<(\w+)> =/g, ": zod.ZodType<$1, $1> =");
  const methods = Object.entries(contract.rpcs).map(([method, rpc]) => {
    const args = schemaName(rpc.args.$ref);
    let result: string;
    if ("$ref" in rpc.result) {
      result = schemaName(rpc.result.$ref);
    } else if (rpc.result.type === "null") {
      result = "zod.null()";
    } else {
      throw new Error(`Unsupported result schema for ${name}.${method}`);
    }
    return `${jsDoc(rpc)}${JSON.stringify(method)}: { args: ${args}, result: ${result} }`;
  });
  return `${documentSchemas(schemas, contract.$defs)}

${jsDoc(contract)}export const ${name} = {
  id: ${JSON.stringify(contract.id)},
  config: ${schemaName(contract.config.$ref)},
  state: ${schemaName(contract.state.$ref)},
${contract.messages ? `  messages: ${schemaName(contract.messages.$ref)},\n` : ""}  rpcs: {\n${methods.join(",\n")}\n},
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
