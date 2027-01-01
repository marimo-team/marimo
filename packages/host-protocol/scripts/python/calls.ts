/* Copyright 2026 Marimo. All rights reserved. */

/** Python operations, from the API's endpoints. */

import { type Schema, SchemaRepresentation } from "effect";
import { type HttpApi, OpenApi } from "effect/http-api";
import { referencePolicy } from "../../src/Host.ts";
import * as Problems from "../../src/Problems.ts";

type Representation = SchemaRepresentation.Representation;

/** The wire side of a schema, with named schemas left as references. */
const wire = (schema: Schema.Top): Representation =>
  SchemaRepresentation.toRepresentation(schema.ast, { referencePolicy })
    .representation;

/** The Python type for the few shapes a request part or a response takes. */
function type(
  representation: Representation,
  local?: ReadonlySet<string>,
): string {
  switch (representation._tag) {
    case "Reference":
      return local?.has(representation.$ref)
        ? representation.$ref
        : `protocol.${representation.$ref}`;
    case "String":
      return "str";
    case "Null":
      return "None";
    default:
      throw new Error(`No Python type for ${representation._tag}`);
  }
}

interface Field {
  readonly name: string;
  readonly wire: string;
  readonly type: string;
  readonly optional: boolean;
}

/** The fields of a request part, required ones first as msgspec needs. */
function fields(
  schema: Schema.Top | undefined,
  local?: ReadonlySet<string>,
): ReadonlyArray<Field> {
  if (schema === undefined) {
    return [];
  }
  const representation = wire(schema);
  if (representation._tag !== "Objects") {
    throw new Error("A request part must be an object");
  }
  return representation.propertySignatures
    .map((signature) => {
      const name = String(signature.name);
      return {
        name: name.replaceAll("-", "_"),
        wire: name,
        type: type(signature.type, local),
        optional: signature.isOptional,
      };
    })
    .toSorted((a, b) => Number(a.optional) - Number(b.optional));
}

// Widest first, so an operation is described by the widest set it declares.
const problemSets = Object.entries({
  Common: Problems.Common,
  Mutation: Problems.Mutation,
})
  .map(([name, union]) => ({
    name: `${name}Problem`,
    members: union.members.map((schema) => type(wire(schema))),
  }))
  .toSorted((a, b) => b.members.length - a.members.length);

/** Problems as the widest named set among them and the rest. */
export function problemUnion(
  problems: ReadonlyArray<string>,
  except?: string,
): string {
  const within = problemSets.find(
    ({ name, members }) =>
      name !== except && members.every((member) => problems.includes(member)),
  );
  return (
    [
      ...(within ? [within.name] : []),
      ...problems.filter((problem) => !within?.members.includes(problem)),
    ].join(" | ") || "Never"
  );
}

interface Operation {
  readonly id: string;
  readonly group: string;
  readonly handler: string;
  readonly name: string;
  readonly summary: string;
  /** The one status the operation answers with, if it only has one. */
  readonly status: number | undefined;
  readonly method: string;
  readonly path: string;
  readonly params: ReadonlyArray<Field>;
  readonly headers: ReadonlyArray<Field>;
  readonly body: string | undefined;
  readonly success: string;
  readonly responses: ReadonlyArray<string>;
  readonly problems: ReadonlyArray<string>;
}

const title = (name: string) => name[0].toUpperCase() + name.slice(1);
const sentence = (text: string) => (text.endsWith(".") ? text : `${text}.`);

const indent = (text: string, depth: number) =>
  text
    .split("\n")
    .map((line) => (line === "" ? line : "    ".repeat(depth) + line))
    .join("\n");

function part(name: string, members: ReadonlyArray<Field>): string {
  const lines = members.map((field) => {
    if (field.name === field.wire && !field.optional) {
      return `${field.name}: ${field.type}`;
    }
    const options = [
      ...(field.name === field.wire ? [] : [`name="${field.wire}"`]),
      ...(field.optional ? ["default=None"] : []),
    ];
    return `${field.name}: ${field.type}${field.optional ? " | None" : ""} = msgspec.field(${options.join(", ")})`;
  });
  return `class ${name}(msgspec.Struct, frozen=True):\n${indent(lines.join("\n"), 1)}\n`;
}

export function operation(
  op: Operation,
  self = `${op.group}.${op.name}`,
): string {
  return [
    `class ${op.name}:`,
    indent(
      [
        `"""${op.summary}"""`,
        "",
        `ID: ClassVar[str] = "${op.id}"`,
        `METHOD: ClassVar[str] = "${op.method}"`,
        `PATH: ClassVar[str] = "${op.path}"`,
        "",
        ...(op.params.length > 0 ? [part("Params", op.params)] : []),
        ...(op.headers.length > 0 ? [part("Headers", op.headers)] : []),
        `class Call(msgspec.Struct, frozen=True, tag_field="operation", tag="${op.id}"):`,
        indent(
          [
            ...(op.params.length > 0 ? [`params: ${self}.Params`] : []),
            ...(op.headers.length > 0 ? [`headers: ${self}.Headers`] : []),
            ...(op.body === undefined ? [] : [`body: ${op.body}`]),
          ].join("\n"),
          1,
        ),
        "",
        `Problem: TypeAlias = ${problemUnion(op.problems)}`,
        `Result: TypeAlias = result.Result[${op.success}, Problem]`,
        `RESPONSES: ClassVar[Responses[Call, Result]] = Responses({ ${op.responses.join(", ")} }, Problem)`,
      ].join("\n"),
      1,
    ),
    "",
  ].join("\n");
}

/** Write the module for the endpoints that `reflect` visits. */
type Reflect = (visit: Parameters<typeof HttpApi.reflect>[1]) => void;

export function operations(reflect: Reflect, local?: ReadonlySet<string>) {
  const groups = new Map<string, Array<Operation>>();
  const collect: Parameters<typeof HttpApi.reflect>[1] = {
    onGroup: ({ group }) => {
      groups.set(group.identifier, []);
    },
    onEndpoint: ({ group, endpoint, mergedAnnotations, successes }) => {
      const annotation = (key: string): string => {
        const value = mergedAnnotations.mapUnsafe.get(key);
        if (typeof value !== "string") {
          throw new Error(`${endpoint.identifier} has no ${key}`);
        }
        return value;
      };
      // A reply with no status is a stream, which is not a single result.
      if (successes.size === 0) {
        return;
      }
      const bodies = [...endpoint.payload.values()].flatMap(({ schemas }) =>
        [...schemas].map((schema) => type(wire(schema), local)),
      );
      if (bodies.length > 1) {
        throw new Error(`${endpoint.identifier} takes more than one body`);
      }
      const replies = new Map<string, Array<number>>();
      const responses: Array<string> = [];
      for (const [status, schemas] of successes) {
        if (schemas.length !== 1) {
          throw new Error(
            `${endpoint.identifier} has multiple bodies for ${status}`,
          );
        }
        const body = type(wire(schemas[0]), local);
        replies.set(body, [...(replies.get(body) ?? []), status]);
        responses.push(`${status}: ${body}`);
      }
      const statuses = [...replies.values()].flat();
      groups.get(group.identifier)?.push({
        id: annotation(OpenApi.Identifier.key),
        group: group.identifier,
        handler: endpoint.identifier,
        name: title(endpoint.identifier),
        summary: sentence(annotation(OpenApi.Summary.key)),
        status: statuses.length === 1 ? statuses[0] : undefined,
        method: endpoint.method,
        path: endpoint.path.replaceAll(/:(\w+)/g, "{$1}"),
        params: fields(endpoint.params, local),
        headers: fields(endpoint.headers, local),
        body: bodies[0],
        // A handler names the status only where it has one to choose.
        success:
          statuses.length === 1
            ? [...replies.keys()][0]
            : [...replies]
                .map(
                  ([body, of]) =>
                    `tuple[Literal[${of.toSorted((a, b) => a - b).join(", ")}], ${body}]`,
                )
                .join(" | "),
        responses,
        // The endpoint's own problems, without those its middleware answers with.
        problems: [...endpoint.error].map((schema) =>
          type(wire(schema), local),
        ),
      });
    },
  };
  reflect(collect);

  return [...groups]
    .map(([name, operations]) => ({ name, operations }))
    .filter(({ operations }) => operations.length > 0);
}

export function calls(
  reflect: Reflect,
  options: { readonly command: string },
): string {
  const { command } = options;
  const served = operations(reflect);
  const all = served.flatMap(({ name, operations }) =>
    operations.map((op) => `${name}.${op.name}`),
  );

  return `# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Generated from packages/host-protocol.
# Regenerate with \`${command}\`.
"""Calls, results, and handlers for each host operation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Generic,
    Literal,${served.some(({ operations }) => operations.some((op) => op.problems.length === 0)) ? "\n    Never," : ""}
    Protocol,
    TypeAlias,
    TypeVar,
    assert_never,
    final,
)

import msgspec

from marimo._core import protocol, result

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import UnionType

# What a host passes each handler besides the call, such as who sent it.
_ContextT_contra = TypeVar("_ContextT_contra", contravariant=True)

${problemSets
  .toReversed()
  .map(
    ({ name, members }) =>
      `${name}: TypeAlias = ${problemUnion(members, name)}`,
  )
  .join("\n")}

_CallT = TypeVar("_CallT")
_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class Responses(Generic[_CallT, _ResultT]):
    """Success and error response types for a host operation."""

    success: Mapping[int, type[msgspec.Struct] | None]
    problems: type[msgspec.Struct] | UnionType


${served
  .map(({ name, operations }) =>
    [
      `class ${name}:`,
      indent(
        [
          ...operations.map((op) => operation(op)),
          "class Handlers(Protocol[_ContextT_contra]):",
          indent(
            operations
              .map((op) =>
                [
                  `async def ${op.handler}(self, call: ${name}.${op.name}.Call, context: _ContextT_contra, /) -> ${name}.${op.name}.Result:`,
                  indent(`"""${op.summary}"""\n...`, 1),
                  "",
                ].join("\n"),
              )
              .join("\n"),
            1,
          ),
        ].join("\n"),
        1,
      ),
    ].join("\n"),
  )
  .join("\n\n")}

Operation: TypeAlias = ${all.map((name) => `type[${name}]`).join(" | ")}

OPERATIONS: tuple[Operation, ...] = (${all.join(", ")},)

Call: TypeAlias = ${all.map((name) => `${name}.Call`).join(" | ")}

Result: TypeAlias = result.Result[tuple[int, msgspec.Struct | None], protocol.Problem]

_T = TypeVar("_T")
_E = TypeVar("_E")


def answered(
    status: int, outcome: result.Result[_T, _E]
) -> result.Result[tuple[int, _T], _E]:
    if outcome.ok:
        return result.Ok((status, outcome.value))
    return outcome


@final
class Api(Generic[_ContextT_contra]):
    """Serves each call with its group's handler."""

    def __init__(self, *, ${served.map(({ name }) => `${name.toLowerCase()}: ${name}.Handlers[_ContextT_contra]`).join(", ")}) -> None:
${indent(served.map(({ name }) => `self._${name.toLowerCase()} = ${name.toLowerCase()}`).join("\n"), 2)}

    async def handle(self, call: Call, context: _ContextT_contra) -> Result:
        match call:
${indent(
  served
    .flatMap(({ name, operations }) =>
      operations.map(
        (op) =>
          `case ${name}.${op.name}.Call():\n    return ${
            op.status === undefined
              ? `await self._${name.toLowerCase()}.${op.handler}(call, context)`
              : `answered(${op.status}, await self._${name.toLowerCase()}.${op.handler}(call, context))`
          }`,
      ),
    )
    .join("\n"),
  3,
)}
        assert_never(call)
`;
}
