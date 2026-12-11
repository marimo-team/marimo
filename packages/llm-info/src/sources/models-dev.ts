/* Copyright 2026 Marimo. All rights reserved. */

import { z } from "zod";
import type { AiModel } from "../index.ts";
import {
  CostSchema,
  ModelLimitsSchema,
  ReasoningOptionSchema,
} from "../metadata.ts";
import { Logger } from "../simple_logger.ts";

const ModelIdSchema = z.object({ id: z.string() });

export const ModelsDevModelSchema = ModelIdSchema.extend({
  name: z.string(),
  reasoning: z.boolean().optional(),
  reasoning_options: z.array(ReasoningOptionSchema).optional(),
  tool_call: z.boolean().optional(),
  status: z.string().optional(),
  release_date: z.string().optional(),
  modalities: z
    .object({
      input: z.array(z.string()).optional(),
      output: z.array(z.string()).optional(),
    })
    .optional(),
  limit: ModelLimitsSchema.optional(),
  cost: CostSchema.optional(),
});

export type ModelsDevModel = z.infer<typeof ModelsDevModelSchema>;

export interface ModelsDevProvider {
  id: string;
  name?: string;
  models: Record<string, ModelsDevModel>;
  /** A failed metadata parse cannot confirm deprecation. */
  unverifiedModelIds?: ReadonlySet<string>;
}

export type ModelsDevApi = Record<string, ModelsDevProvider>;

const DEFAULT_URL = "https://models.dev/api.json";

export function parseModelsDev(raw: unknown): ModelsDevApi {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    throw new Error("models.dev response is not an object");
  }

  const out: ModelsDevApi = {};
  let skippedModels = 0;

  for (const [providerId, providerRaw] of Object.entries(
    raw as Record<string, unknown>,
  )) {
    if (
      typeof providerRaw !== "object" ||
      providerRaw === null ||
      Array.isArray(providerRaw)
    ) {
      Logger.warn(
        `models.dev: skipping provider "${providerId}" (not an object)`,
      );
      continue;
    }
    const providerObj = providerRaw as {
      id?: unknown;
      name?: unknown;
      models?: unknown;
    };
    if (
      typeof providerObj.models !== "object" ||
      providerObj.models === null ||
      Array.isArray(providerObj.models)
    ) {
      Logger.warn(`models.dev: skipping provider "${providerId}" (no models)`);
      continue;
    }

    const models: Record<string, ModelsDevModel> = {};
    const unverifiedModelIds = new Set<string>();
    for (const [modelId, modelRaw] of Object.entries(
      providerObj.models as Record<string, unknown>,
    )) {
      const parsed = ModelsDevModelSchema.safeParse(modelRaw);
      if (parsed.success) {
        models[modelId] = parsed.data;
      } else {
        const identity = ModelIdSchema.safeParse(modelRaw);
        unverifiedModelIds.add(identity.success ? identity.data.id : modelId);
        skippedModels += 1;
        Logger.warn(
          `models.dev: skipping ${providerId}/${modelId} (${parsed.error.issues[0]?.message ?? "validation error"})`,
        );
      }
    }

    out[providerId] = {
      id: typeof providerObj.id === "string" ? providerObj.id : providerId,
      name: typeof providerObj.name === "string" ? providerObj.name : undefined,
      models,
      ...(unverifiedModelIds.size > 0 && { unverifiedModelIds }),
    };
  }

  if (skippedModels > 0) {
    Logger.warn(
      `models.dev: skipped ${skippedModels} malformed model(s) total`,
    );
  }

  return out;
}

export async function fetchModelsDev(
  url: string = DEFAULT_URL,
): Promise<ModelsDevApi> {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(
      `Failed to fetch ${url}: ${response.status} ${response.statusText}`,
    );
  }
  const json = (await response.json()) as unknown;
  return parseModelsDev(json);
}

/** Derive reasoning controls and token limits supplied by an upstream model. */
export function deriveModelMetadata(
  source: ModelsDevModel,
): Pick<AiModel, "reasoning_options" | "limits"> {
  const metadata: Pick<AiModel, "reasoning_options" | "limits"> = {};
  if (source.reasoning && source.reasoning_options !== undefined) {
    metadata.reasoning_options = source.reasoning_options;
  }
  if (source.limit && Object.keys(source.limit).length > 0) {
    metadata.limits = source.limit;
  }
  return metadata;
}
