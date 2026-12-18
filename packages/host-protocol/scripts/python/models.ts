/* Copyright 2026 Marimo. All rights reserved. */

/** Python records, from the OpenAPI document's schemas. */

import { carried } from "./events.ts";

type Json =
  | null
  | boolean
  | number
  | string
  | ReadonlyArray<Json>
  | { readonly [key: string]: Json };

/** A JSON Schema. */
interface Node {
  readonly [key: string]: Json;
}

const isNode = (value: unknown): value is Node =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const nodes = (value: Json | undefined): ReadonlyArray<Node> =>
  Array.isArray(value) ? value.filter(isNode) : [];

const PREFIX = "#/components/schemas/";

const referenced = (node: Node): string => {
  const reference = String(node.$ref);
  if (!reference.startsWith(PREFIX)) {
    throw new Error(`Expected a reference to a component: ${reference}`);
  }
  return reference.slice(PREFIX.length);
};

/** A JSON value as Python writes it. */
function literal(value: Json): string {
  if (value === null) {
    return "None";
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "number" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map(literal).join(", ")}]`;
  }
  return `{${Object.entries(value)
    .map(([key, member]) => `${JSON.stringify(key)}: ${literal(member)}`)
    .join(", ")}}`;
}

/** What msgspec's `Meta` says about a schema, by JSON Schema keyword. */
const META: ReadonlyArray<readonly [keyword: string, argument: string]> = [
  ["description", "description"],
  ["examples", "examples"],
  ["minimum", "ge"],
  ["maximum", "le"],
  ["maxLength", "max_length"],
  ["minLength", "min_length"],
  ["minItems", "min_length"],
  ["pattern", "pattern"],
];

/** Attach a schema's description and limits to the type that carries them. */
function annotated(type: string, node: Node): string {
  const meta = META.flatMap(([keyword, argument]) =>
    node[keyword] === undefined
      ? []
      : [`${argument}=${literal(node[keyword])}`],
  );
  return meta.length === 0
    ? type
    : `Annotated[${type}, Meta(${meta.join(", ")})]`;
}

/** The Python type of a schema. */
function type(node: Node): string {
  if ("$ref" in node) {
    return annotated(referenced(node), node);
  }
  if ("anyOf" in node) {
    const members = nodes(node.anyOf);
    const present = members.filter((member) => member.type !== "null");
    // What is said of a value that may be null is said of the value.
    const { description, examples } = node;
    const said = {
      ...(description === undefined ? {} : { description }),
      ...(examples === undefined ? {} : { examples }),
    };
    const union =
      present.length === 1
        ? type({ ...said, ...present[0] })
        : annotated(present.map(type).join(" | "), said);
    return present.length < members.length ? `${union} | None` : union;
  }
  if (Array.isArray(node.enum)) {
    return annotated(`Literal[${node.enum.map(literal).join(", ")}]`, node);
  }
  switch (node.type) {
    case "string":
      return annotated(node.format === "date-time" ? "datetime" : "str", node);
    case "integer":
      return annotated("int", node);
    case "number":
      return annotated("float", node);
    case "boolean":
      return annotated("bool", node);
    case "null":
      return "None";
    case "array":
      if (!isNode(node.items)) {
        throw new Error("An array must say what it holds");
      }
      // msgspec decodes a tuple from a JSON array, and a tuple cannot change.
      return annotated(`tuple[${type(node.items)}, ...]`, node);
    case "object": {
      const members = node.additionalProperties;
      const mapping = `dict[str, ${isNode(members) ? type(members) : "Any"}]`;
      // An object that admits no members is always empty.
      return members === false
        ? `Annotated[${mapping}, Meta(max_length=0)]`
        : annotated(mapping, node);
    }
    default:
      throw new Error(`No Python type for ${JSON.stringify(node)}`);
  }
}

/** The one value of a property that only ever has one, if it is such. */
function constant(node: Json | undefined): string | undefined {
  return isNode(node) &&
    node.type === "string" &&
    Array.isArray(node.enum) &&
    node.enum.length === 1 &&
    node.default === undefined
    ? String(node.enum[0])
    : undefined;
}

const isStruct = (node: Node | undefined): boolean =>
  node !== undefined && node.type === "object" && isNode(node.properties);

/**
 * Find the property that tells the members of each union of structs apart.
 *
 * msgspec decodes such a union by one tag field, so every member names it in
 * its class definition instead of carrying it as a field.
 */
function tags(schemas: Readonly<Record<string, Node>>) {
  const found = new Map<string, { field: string; tag: string }>();
  const visit = (value: Json) => {
    if (Array.isArray(value)) {
      value.forEach(visit);
      return;
    }
    if (!isNode(value)) {
      return;
    }
    Object.values(value).forEach(visit);
    const members = nodes(value.anyOf)
      .filter((member) => member.type !== "null")
      .map((member) => ("$ref" in member ? referenced(member) : undefined));
    if (
      members.length < 2 ||
      !members.every(
        (member): member is string =>
          member !== undefined && isStruct(schemas[member]),
      )
    ) {
      return;
    }
    const properties = (member: string) => schemas[member].properties as Node;
    const fields = Object.keys(properties(members[0])).filter((field) => {
      const values = members.map((member) =>
        constant(properties(member)[field]),
      );
      return (
        values.every((tag) => tag !== undefined) &&
        new Set(values).size === values.length
      );
    });
    if (fields.length !== 1) {
      throw new Error(
        `Expected one field to tell ${members.join(", ")} apart, found ${fields.length}`,
      );
    }
    const [field] = fields;
    for (const member of members) {
      const tag = String(constant(properties(member)[field]));
      const known = found.get(member);
      if (known !== undefined && known.field !== field) {
        throw new Error(`${member} is told apart by two different fields`);
      }
      found.set(member, { field, tag });
    }
  };
  visit(schemas);
  return found;
}

/** A field's type, apart from whether the field may be null. */
const present = (expression: string) => expression.replace(/ \| None$/, "");

const shareable = (field: string, expression: string) =>
  `${field}: ${expression}`;

/**
 * Name the described field types that many structs repeat.
 *
 * A field such as the `request_id` of every message is the same long
 * annotation each time. It is written once, under a private name, and the
 * structs refer to it.
 */
function shared(
  schemas: Readonly<Record<string, Node>>,
  written: (name: string) => boolean,
) {
  const counts = new Map<string, Map<string, number>>();
  for (const [name, node] of Object.entries(schemas)) {
    if (!isStruct(node) || !written(name)) {
      continue;
    }
    for (const [field, value] of Object.entries(node.properties as Node)) {
      const { default: _, ...property } = value as Node;
      const expression = present(type(property));
      if (expression.includes("Meta(")) {
        const seen = counts.get(field) ?? new Map<string, number>();
        seen.set(expression, (seen.get(expression) ?? 0) + 1);
        counts.set(field, seen);
      }
    }
  }
  const named = new Map<string, { name: string; expression: string }>();
  for (const [field, seen] of counts) {
    const [expression, count] = [...seen].toSorted(([, a], [, b]) => b - a)[0];
    if (count >= 3) {
      const name = `_${field
        .split("_")
        .map((part) => part[0].toUpperCase() + part.slice(1))
        .join("")}`;
      named.set(shareable(field, expression), { name, expression });
    }
  }
  return named;
}

function struct(
  name: string,
  node: Node,
  tag: { field: string; tag: string } | undefined,
  names: ReadonlyMap<string, { name: string }>,
): string {
  const properties = node.properties as Node;
  const required = new Set<string>();
  for (const key of Array.isArray(node.required) ? node.required : []) {
    required.add(String(key));
  }
  const fields = Object.keys(properties)
    .toSorted()
    .filter((field) => field !== tag?.field)
    .map((field) => {
      const { default: preset, ...property } = properties[field] as Node;
      const member = field.replaceAll(".", "_");
      if (
        !/^[a-z_][a-z0-9_]*$/i.test(member) ||
        (member !== field && member in properties)
      ) {
        throw new Error(`${name}.${field} is not a Python name`);
      }
      const optional = !required.has(field);
      // A member that may be left out is `UNSET` unless the schema gives it
      // a value, and a default of null is the same as leaving it out.
      const value =
        preset === undefined || preset === null
          ? optional
            ? "UNSET"
            : undefined
          : literal(preset);
      const written = type(property);
      const expression = present(written);
      const annotation =
        names.get(shareable(field, expression))?.name ?? expression;
      return {
        value,
        // A union reads best with `None` last.
        line: `${member}: ${annotation}${optional ? " | UnsetType" : ""}${
          written === expression ? "" : " | None"
        }${member !== field ? ` = msgspec.field(name=${literal(field)}${value === undefined ? "" : `, default=${value}`})` : value === undefined ? "" : ` = ${value}`}`,
      };
    })
    // msgspec takes the fields without a default first.
    .toSorted(
      (a, b) => Number(a.value !== undefined) - Number(b.value !== undefined),
    );
  const options = [
    "Struct",
    "frozen=True",
    ...(node.additionalProperties === false
      ? ["forbid_unknown_fields=True"]
      : []),
    ...(tag === undefined
      ? []
      : [`tag_field=${literal(tag.field)}`, `tag=${literal(tag.tag)}`]),
  ];
  return [
    `class ${name}(${options.join(", ")}):`,
    ...(fields.length === 0
      ? ["    pass"]
      : fields.map(({ line }) => `    ${line}`)),
    // Displaying a discovered host in a notebook must not reveal its token.
    ...(name === "HostRecord"
      ? [
          "",
          "    def __rich_repr__(self) -> list[tuple[str, object]]:",
          '        return [("name", self.name), ("url", self.url), ("process", self.process)]',
          "",
          "    def __repr__(self) -> str:",
          '        return f"HostRecord(name={self.name!r}, url={self.url!r}, process={self.process!r})"',
        ]
      : []),
  ].join("\n");
}

const JSON_VALUE = `if TYPE_CHECKING:
    JsonValue: TypeAlias = (
        str
        | int
        | float
        | bool
        | list["JsonValue"]
        | dict[str, "JsonValue"]
        | None
    )
else:
    # msgspec cannot decode recursive aliases. Its JSON decoder returns JSON values.
    JsonValue = object`;

/**
 * The events that only wrap some data, by the data each one wraps.
 *
 * They all carry the same optional cursor, so one generic struct holds it and
 * each event names only its tag and its data.
 */
function envelopes(
  schemas: Readonly<Record<string, Node>>,
  told: ReadonlyMap<string, { field: string; tag: string }>,
) {
  const wrapped = new Map<string, string>();
  let cursor: Node | undefined;
  for (const member of nodes(schemas.Event?.anyOf)) {
    const name = referenced(member);
    const node = schemas[name];
    const properties = node.properties as Node;
    const required = Array.isArray(node.required) ? node.required : [];
    const fields = Object.keys(properties)
      .filter((field) => field !== told.get(name)?.field)
      .toSorted();
    const { data, id } = properties;
    if (
      fields.join() !== "data,id" ||
      !required.includes("data") ||
      required.includes("id") ||
      node.additionalProperties === false ||
      !isNode(data) ||
      !isNode(id) ||
      Object.keys(data).join() !== "$ref" ||
      JSON.stringify(cursor ?? id) !== JSON.stringify(id)
    ) {
      continue;
    }
    cursor = id;
    wrapped.set(name, referenced(data));
  }
  return { cursor, wrapped };
}

/** The names a schema needs defined before it, which a struct never does. */
function needs(node: Node): ReadonlyArray<string> {
  if (isStruct(node)) {
    return [];
  }
  const found = new Set<string>();
  const visit = (value: Json) => {
    if (Array.isArray(value)) {
      value.forEach(visit);
    } else if (isNode(value)) {
      if ("$ref" in value) {
        found.add(referenced(value));
      }
      Object.values(value).forEach(visit);
    }
  };
  visit(node);
  return [...found];
}

/** Write the module for the document's component schemas. */
export function modelDefinitions(document: unknown) {
  const components = isNode(document) ? document.components : undefined;
  const schemas = isNode(components) ? components.schemas : undefined;
  if (!isNode(schemas)) {
    throw new Error("The document has no component schemas");
  }
  const all = schemas as Readonly<Record<string, Node>>;
  const told = tags(all);
  const { cursor, wrapped } = envelopes(all, told);
  const events = "Event" in all ? carried(document) : undefined;
  // An event that carries a record gives it directly, past its message.
  const records = new Map(
    (events?.records ?? []).map((record) => [record.event, record]),
  );
  const removed = events?.removed;
  const ids = new Map(
    removed === undefined
      ? []
      : events?.removals.map((removal) => [removal.message, removal.id]),
  );
  // An event in an envelope writes no fields of its own.
  const names = shared(all, (name) => !wrapped.has(name) && !ids.has(name));
  const aliases = new Map(
    [...names.values()].map(({ name, expression }) => [name, expression]),
  );
  if (cursor !== undefined && "Envelope" in all) {
    throw new Error("A schema is already named Envelope");
  }

  const definition = (name: string): string => {
    const node = all[name];
    if (Object.keys(node).length === 0) {
      if (name !== "JsonValue") {
        throw new Error(`${name} says nothing about its values`);
      }
      return JSON_VALUE;
    }
    const data = wrapped.get(name);
    const tag = told.get(name);
    if (data !== undefined && tag !== undefined) {
      const record = records.get(name);
      const id = ids.get(data);
      return [
        `class ${name}(Envelope[${
          id === undefined ? data : `${removed?.name}[${id}]`
        }], frozen=True, tag_field=${literal(tag.field)}, tag=${literal(tag.tag)}):`,
        ...(record === undefined
          ? ["    pass"]
          : [
              "    @property",
              `    def record(self) -> ${record.body}:`,
              `        return self.data.${record.field}`,
            ]),
      ].join("\n");
    }
    if (isStruct(node)) {
      return struct(name, node, tag, names);
    }
    // An id is a string that only its own kind of object may be named by.
    if (
      node.type === "string" &&
      node.enum === undefined &&
      node.format === undefined
    ) {
      return [
        "if TYPE_CHECKING:",
        `    ${name} = NewType("${name}", str)`,
        "else:",
        `    ${name} = NewType("${name}", ${type(node)})`,
      ].join("\n");
    }
    return `${name}: TypeAlias = ${type(node)}`;
  };

  // Each name comes after the names its definition evaluates.
  // A shared field type comes as soon as the names it uses are defined.
  const uses = (name: string): ReadonlyArray<string> => {
    const expression = aliases.get(name);
    return expression === undefined
      ? needs(all[name])
      : Object.keys(all).filter((other) =>
          new RegExp(`\\b${other}\\b`).test(expression),
        );
  };
  // An event needs its data, or its removal's id, defined first.
  const evaluated = (event: string) => {
    const data = wrapped.get(event);
    return data === undefined ? undefined : (ids.get(data) ?? data);
  };
  const pending = new Set([
    ...aliases.keys(),
    ...Object.keys(all)
      .filter((name) => !ids.has(name))
      .toSorted(),
  ]);
  const definitions: Array<string> = [];
  while (pending.size > 0) {
    // Naming an envelope's data evaluates it, as an alias evaluates its members.
    const ready = [...pending].find((name) =>
      [...uses(name), ...(wrapped.has(name) ? [evaluated(name)] : [])].every(
        (need) => need === undefined || !pending.has(need),
      ),
    );
    if (ready === undefined) {
      throw new Error(`These schemas refer to each other: ${[...pending]}`);
    }
    pending.delete(ready);
    const expression = aliases.get(ready);
    definitions.push(
      expression === undefined
        ? definition(ready)
        : `${ready}: TypeAlias = ${expression}`,
    );
  }
  if (removed !== undefined) {
    const like = all[removed.like];
    const message = struct(
      removed.name,
      {
        ...like,
        properties: {
          ...(like.properties as Node),
          id: { $ref: `${PREFIX}_IdT` },
        },
      },
      undefined,
      names,
    ).replace("(Struct, ", "(Struct, Generic[_IdT], ");
    definitions.unshift(`_IdT = TypeVar("_IdT", bound=str)\n\n\n${message}`);
  }
  if (cursor !== undefined) {
    definitions.unshift(
      [
        '_DataT = TypeVar("_DataT")',
        "",
        "",
        "class Envelope(Struct, Generic[_DataT], frozen=True):",
        "    data: _DataT",
        `    id: ${type(cursor)} | UnsetType = UNSET`,
      ].join("\n"),
    );
  }
  return { body: definitions.join("\n\n\n"), generic: cursor !== undefined };
}

export function models(
  document: unknown,
  options: { readonly command: string },
): string {
  const { body, generic } = modelDefinitions(document);

  return `# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Generated from packages/host-protocol.
# Regenerate with \`${options.command}\`.
# ruff: noqa: TC003 - msgspec resolves annotations at runtime
"""Python types for the marimo host protocol."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Annotated${/\bAny\b/.test(body) ? ", Any" : ""}${
    generic ? ", Generic" : ""
  }, Literal, NewType, TypeAlias${generic ? ", TypeVar" : ""}

${body.includes("msgspec.field(") ? "import msgspec\n" : ""}from msgspec import UNSET, Meta, Struct, UnsetType

${body}
`;
}
