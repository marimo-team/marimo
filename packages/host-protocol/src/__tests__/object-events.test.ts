/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { OpenApi } from "effect/http-api";
import { expect, expectTypeOf, it } from "vitest";
import { carried } from "../../scripts/python/events.ts";
import { referencePolicy } from "../Host.ts";
import type { ObjectDefinition } from "../Objects.ts";
import { makeHostContract } from "../contract.ts";
import { defineFeature } from "../experimental/defineFeature.ts";
import { derive } from "../model/Events.ts";

const id = Schema.String.pipe(Schema.brand("JobId")).annotate({
  identifier: "JobId",
});
const Job = Schema.Struct({
  id,
  label: Schema.String,
  percent: Schema.Number,
}).annotate({
  identifier: "Job",
});
const JobPatch = Schema.Struct({ id, percent: Schema.Number }).annotate({
  identifier: "JobPatch",
});
const JobPost = Schema.Struct({ id, text: Schema.String }).annotate({
  identifier: "JobPost",
});
const job = {
  kind: "job",
  streams: ["notebook"],
  put: Job,
  patch: JobPatch,
  post: JobPost,
  delete: true,
} as const;
const { events, Api } = makeHostContract([defineFeature({ objects: [job] })]);

it.each([true, false])(
  "infers conditional events with enabled=%s",
  (enabled) => {
    const { NotebookStreamEvent } = derive([
      {
        kind: "job",
        streams: ["notebook"],
        put: Job,
        ...(enabled ? { patch: JobPatch, post: JobPost } : {}),
      },
      { kind: "other", streams: ["notebook"], put: Job },
    ]);
    type Event = typeof NotebookStreamEvent.Type;
    type Patch = Extract<Event, { event: "job.patched" }>;
    type Post = Extract<Event, { event: "job.posted" }>;
    expectTypeOf<Patch["data"]["patch"]>().toEqualTypeOf<
      typeof JobPatch.Type
    >();
    expectTypeOf<Post["data"]["message"]>().toEqualTypeOf<
      typeof JobPost.Type
    >();
    expectTypeOf<Extract<Event["event"], `other.${string}`>>().toBeNever();

    const names = new Set(
      NotebookStreamEvent.members.map((member) => member.fields.event.literal),
    );
    expect(names.has("job.patched")).toBe(enabled);
    expect(names.has("job.posted")).toBe(enabled);
  },
);

it("carries patches and messages on the object's stream under one kind", () => {
  const time = "2026-12-18T09:00:00Z";
  const decode = Schema.decodeUnknownSync(events.NotebookStreamEvent);
  const patch = {
    event: "job.patched",
    id: "42",
    data: { patch: { id: "j1", percent: 50 }, time },
  };
  const post = {
    event: "job.posted",
    id: "43",
    data: { message: { id: "j1", text: "Compiling" }, time },
  };
  const change = decode(patch);
  expect.assert(change.event === "job.patched");
  expectTypeOf(change.data.patch).toEqualTypeOf<typeof JobPatch.Type>();
  const message = decode(post);
  expect.assert(message.event === "job.posted");
  expectTypeOf(message.data.message).toEqualTypeOf<typeof JobPost.Type>();
  expect(Schema.is(events.ObjectKind)("job")).toBe(true);
  for (const frame of [patch, post]) {
    expect(Schema.is(events.ObjectKind)(frame.event)).toBe(false);
    expect(Schema.is(events.CatalogStreamEvent)(frame)).toBe(false);
    const { time: _, ...data } = frame.data;
    expect(Schema.is(events.NotebookStreamEvent)({ ...frame, data })).toBe(
      false,
    );
  }
});

it("generates one snapshot record and two timed messages for Python", () => {
  const { records, removals } = carried(
    OpenApi.fromApi(Api, { referencePolicy }),
  );
  expect(records.filter(({ body }) => body.startsWith("Job"))).toMatchObject([
    { body: "Job", field: "job", timed: false },
    { body: "JobPatch", field: "patch", timed: true },
    { body: "JobPost", field: "message", timed: true },
  ]);
  expect(removals).toContainEqual(
    expect.objectContaining({ event: "JobRemovedEvent", id: "JobId" }),
  );
});

it("rejects an object kind that shadows a generated event", () => {
  const other = {
    kind: "job.posted",
    streams: ["catalog"],
    put: Schema.Struct({ label: Schema.String }),
  } as const;
  expect(() =>
    makeHostContract([defineFeature({ objects: [job, other] })]),
  ).toThrow("Duplicate event name: job.posted");
});

it("requires a distinct named payload with the record's id", () => {
  const unnamed = Schema.Struct({ id, text: Schema.String });
  const wrongId = Schema.Struct({ id: Schema.String }).annotate({
    identifier: "Other",
  });
  const withPost = (post: NonNullable<ObjectDefinition["post"]>) =>
    makeHostContract([defineFeature({ objects: [{ ...job, post }] })]);
  expect(() => withPost(unnamed)).toThrow("job.post requires a named payload");
  expect(() => withPost(wrongId)).toThrow(
    "job.post must use the id schema of job",
  );
  expect(() => withPost(JobPatch)).toThrow(
    "job.patch and job.post share a payload schema",
  );
});
