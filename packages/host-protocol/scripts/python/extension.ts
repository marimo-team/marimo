/* Copyright 2026 Marimo. All rights reserved. */

/** Python bindings owned by one marimo notebook extension. */
import { HttpApi, OpenApi } from "effect/http-api";
import { referencePolicy } from "../../src/Host.ts";
import { makeHostContract } from "../../src/contract.ts";
import { features } from "../../src/experimental/index.ts";
import type { Feature } from "../../src/experimental/defineFeature.ts";
import type { ExtensionModes } from "../../src/marimo/defineHostExtension.ts";
import { operation, operations, problemUnion } from "./calls.ts";
import { carried } from "./events.ts";
import { modelDefinitions } from "./models.ts";

export type NotebookExtension = Feature & {
  readonly name: `marimo.${string}`;
  readonly modes: ExtensionModes;
};

export function extensionModule(
  extension: NotebookExtension,
  portable: ReadonlySet<string>,
  command: string,
) {
  const { Api } = makeHostContract([...features, extension]);
  const doc = OpenApi.fromApi(Api, { referencePolicy });
  const record = carried(doc).records.find((r) => r.field === extension.name);
  if (!record) {
    throw new Error(`Missing retained record for ${extension.name}`);
  }
  const schemas = Object.fromEntries(
    Object.entries(doc.components.schemas).filter(
      ([name]) => !portable.has(name) && name !== record.event,
    ),
  );
  const { body } = modelDefinitions({ components: { schemas } });
  const endpoints = operations(
    (visit) => HttpApi.reflect(Api, visit),
    new Set(Object.keys(schemas)),
  )
    .flatMap(({ operations }) => operations)
    .filter((op) => op.path.startsWith(`/extensions/${extension.name}/`))
    .map((op) => {
      const prefix = `notebook.extensions.${extension.name.slice("marimo.".length)}.`;
      const name = op.id.slice(prefix.length);
      if (!op.id.startsWith(prefix) || !/^[a-z][a-z0-9_]*$/.test(name)) {
        throw new Error(
          `Expected an extension operation under ${prefix}: ${op.id}`,
        );
      }
      return {
        ...op,
        handler: name,
        name: name[0].toUpperCase() + name.slice(1),
      };
    });
  const names = endpoints.map((op) => op.name);
  const problems = problemUnion([
    ...new Set(endpoints.flatMap((op) => op.problems)),
  ]);
  const methods = endpoints.map(
    (op) =>
      `    async def ${op.handler}(self, call: ${op.name}.Call, /) -> ${op.name}.Result: ...`,
  );
  const cases = endpoints.map((op) => {
    const call = `await handlers.${op.handler}(call)`;
    const reply =
      op.status === undefined
        ? call
        : `protocol.api.answered(${op.status}, ${call})`;
    return `        case ${op.name}.Call():\n            return ${reply}`;
  });
  const modes = extension.modes.map(
    (mode) => `SessionMode.${mode.toUpperCase()}`,
  );
  const recordSource = `MODES: Final = frozenset({${modes.join(", ")}})


${body}


class ${record.event}(ExtensionEvent, frozen=True, tag="${record.field}"):
    data: ${record.message}


def event(record: ${record.body}, *, request_id: str | UnsetType = UNSET, time: datetime | UnsetType = UNSET) -> ${record.event}:
    return ${record.event}(${record.message}(${record.field.replaceAll(".", "_")}=record, request_id=request_id, time=time))
`;
  const source =
    endpoints.length === 0
      ? recordSource
      : `${recordSource}

${endpoints.map((op) => operation(op, op.name)).join("\n\n")}


class Handlers(Protocol):
    """Operations an implementation of \`${extension.name}\` must provide."""

${methods.join("\n\n")}


OPERATIONS = (${names.join(", ")},)
Call: TypeAlias = ${names.map((name) => `${name}.Call`).join(" | ")}


async def handle(handlers: Handlers, call: Call) -> result.Result[tuple[int, msgspec.Struct | None], ${problems}]:
    match call:
${cases.join("\n")}
    assert_never(call)
`;
  const uses = (name: string) =>
    new RegExp(`(?<![.\\w])${name}\\b`).test(source);
  const imports = (module: string, candidates: ReadonlyArray<string>) => {
    const needed = candidates.filter(uses);
    return needed.length ? [`from ${module} import ${needed.join(", ")}`] : [];
  };
  return `# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Regenerate with \`${command}\`.
# ruff: noqa: TC003 - msgspec resolves annotations at runtime
"""Python bindings for the \`${extension.name}\` notebook extension.

${
  endpoints.length === 0
    ? "The host publishes this read-only record with `event`."
    : `Each operation defines a \`Call\` type for its decoded request and a
\`Result\` type for its handler's response. The host uses \`event\`
to publish the extension's record and \`handle\` to dispatch a call to
the handlers for one notebook.`
}
"""

from __future__ import annotations

from datetime import datetime
${imports("typing", ["TYPE_CHECKING", "Annotated", "Any", "Final", "Literal", "Never", "NewType", "Protocol", "TypeAlias", "TypeVar", "assert_never"]).join("\n")}

import msgspec
${imports("msgspec", ["UNSET", "Meta", "Struct", "UnsetType"]).join("\n")}

${[...imports("marimo._core", ["protocol", "result"]), ...imports("marimo._core.protocol", [...portable].toSorted()), ...imports("marimo._core.protocol.api", ["CommonProblem", "MutationProblem"])].join("\n")}
from marimo._core.stream import ExtensionEvent
from marimo._session.model import SessionMode

${source}`;
}
