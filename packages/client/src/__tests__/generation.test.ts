/* Copyright 2026 Marimo. All rights reserved. */

import NodeChildProcess from "node:child_process";
import NodeFs from "node:fs";
import NodePath from "node:path";
import NodeUrl from "node:url";
import { expect, it } from "vitest";

it.each(["stable", "catalog feature"] as const)(
  "delivers the generated %s stream kinds",
  (selection) => {
    const root = NodeUrl.fileURLToPath(new URL("../../", import.meta.url));
    // Keep the temporary bindings in the package so Node can resolve zod.
    const project = NodeFs.mkdtempSync(NodePath.join(root, ".protocol-test-"));
    const output = NodePath.join(project, "src");
    try {
      NodeFs.cpSync(NodePath.join(root, "src"), output, {
        recursive: true,
        // Package tests target the checked-in feature selection.
        filter: (path) => NodePath.basename(path) !== "__tests__",
      });
      const command = [
        "--experimental-strip-types",
        NodePath.join(root, "scripts/generate-protocol.ts"),
        "--output-dir",
        output,
      ];
      const host = NodePath.join(root, "../host-protocol");
      const input =
        selection === "stable"
          ? NodeChildProcess.execFileSync("node", ["scripts/openapi.ts"], {
              cwd: host,
            })
          : NodeChildProcess.execFileSync(
              "node",
              [
                "--input-type=module",
                "-e",
                `
        import { Schema } from "effect";
        import { OpenApi } from "effect/http-api";
        import { makeHostContract } from "./src/contract.ts";
        import { defineFeature } from "./src/experimental/defineFeature.ts";
        import { features } from "./src/experimental/index.ts";
        import { referencePolicy } from "./src/Host.ts";
        const id = Schema.String.pipe(Schema.brand("BadgeId")).annotate({ identifier: "BadgeId" });
        const badge = Schema.Struct({ id, label: Schema.String }).annotate({ identifier: "Badge" });
        const award = Schema.Struct({ id, recipient: Schema.String }).annotate({ identifier: "Award" });
        const feature = defineFeature({ objects: [{
          kind: "project.badge", put: badge, streams: ["catalog"], post: award,
        }] });
        console.log(JSON.stringify(OpenApi.fromApi(makeHostContract([...features, feature]).Api, { referencePolicy })));
      `,
              ],
              { cwd: host },
            );
      NodeChildProcess.execFileSync("node", command, { input, stdio: "pipe" });
      NodeChildProcess.execFileSync("node", [...command, "--check"], {
        input,
        stdio: "pipe",
      });
      if (selection === "catalog feature") {
        NodeFs.writeFileSync(
          NodePath.join(output, "selection.ts"),
          `
          import type { StreamEvent } from "./transport/stream.ts";
          const name = "project.badge.posted" satisfies StreamEvent<"project.badge">["event"];
          // @ts-expect-error A project subscription excludes project.badge events.
          name satisfies StreamEvent<"project">["event"];
          `,
        );
        NodeFs.copyFileSync(
          NodePath.join(root, "tsconfig.json"),
          NodePath.join(project, "tsconfig.json"),
        );
        NodeChildProcess.execFileSync(
          "node",
          [
            NodePath.join(root, "node_modules/typescript/bin/tsc"),
            "-p",
            project,
          ],
          { stdio: "inherit" },
        );
      }
      const kinds = NodeUrl.pathToFileURL(
        NodePath.join(output, "kinds.ts"),
      ).href;
      const protocol = NodeUrl.pathToFileURL(
        NodePath.join(output, "protocol.ts"),
      ).href;
      const stream = NodeUrl.pathToFileURL(
        NodePath.join(output, "transport/stream.ts"),
      ).href;
      const result = NodeChildProcess.execFileSync(
        "node",
        [
          "--experimental-strip-types",
          "--input-type=module",
          "-e",
          `
      import assert from "node:assert/strict";
      import * as Protocol from ${JSON.stringify(protocol)};
      import { EventStream } from ${JSON.stringify(stream)};
      assert.equal("Analysis" in Protocol, ${selection === "catalog feature"});
      assert.equal(Protocol.ObjectKind.options.includes("analysis"), ${selection === "catalog feature"});
      const { catalogKinds, notebookKinds } = await import(${JSON.stringify(kinds)});
      const catalog = new EventStream({}, catalogKinds);
      const catalogEvents = [];
      catalog.subscribe(event => catalogEvents.push(event.event));
      const stream = new EventStream({}, notebookKinds);
      const projects = new EventStream({ kinds: ["project"] }, catalogKinds);
      const projectEvents = [];
      projects.subscribe(event => projectEvents.push(event.event));
      const received = [];
      stream.subscribe(event => received.push(event));
      const badge = { event: "project.badge", data: { "project.badge": { id: "b1", label: "new" } } };
      const awarded = {
        event: "project.badge.posted", id: "42",
        data: { message: { id: "b1", recipient: "A" }, time: "2026-12-18T09:00:00Z" },
      };
      for (const target of [catalog, projects, stream]) {
        target.receive(badge);
        target.receive(awarded);
      }
      assert(!catalogKinds.includes(awarded.event));
      assert.deepEqual(catalogEvents, ${selection === "stable" ? "[]" : "[badge.event, awarded.event]"});
      assert.deepEqual(projectEvents, []);
      assert.deepEqual(received, []);
      const unknown = ${selection === "stable" ? '"analysis"' : '"future"'};
      stream.receive({ event: unknown, data: {} });
      stream.receive({ event: "ready", id: "1", data: {} });
      stream.receive({ event: unknown, id: "2", data: {} });
      assert.equal(stream.cursor, "2");
      assert.equal(stream.resume(), "2");
      stream.receive({ event: unknown, id: "3", data: {} });
      stream.receive({ event: "ready", id: "3", data: {} });
      stream.receive({ event: "reset", data: {} });
      assert.equal(stream.cursor, null);
      assert.deepEqual(received, [
        { event: "ready", id: "1", data: {} },
        { event: "ready", id: "3", data: {} },
        { event: "reset", data: {} },
      ]);
      console.log("stream kinds verified");
    `,
        ],
        { encoding: "utf8" },
      );
      expect(result.trim()).toBe("stream kinds verified");
    } finally {
      NodeFs.rmSync(project, { recursive: true, force: true });
    }
  },
  30_000,
);
