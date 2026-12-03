/* Copyright 2026 Marimo. All rights reserved. */
import { describe, expect, it } from "vitest";
import {
  isDetectedSourceConnected,
  matchesDiscoveryGroup,
  type DetectedDataSource,
} from "../data-source-discovery";

function source(
  overrides: Partial<DetectedDataSource> &
    Pick<DetectedDataSource, "id" | "integration" | "category" | "displayName">,
): DetectedDataSource {
  return {
    confidence: "high",
    origins: [],
    configuration: [],
    code: "",
    hidesWhen: { kind: "dialect", substrings: [overrides.integration] },
    ...overrides,
  };
}

describe("matchesDiscoveryGroup", () => {
  const postgres = source({
    id: "postgres",
    integration: "postgres",
    category: "database",
    displayName: "PostgreSQL",
  });
  const iceberg = source({
    id: "iceberg",
    integration: "pyiceberg",
    category: "catalog",
    displayName: "PyIceberg",
  });
  const s3 = source({
    id: "s3",
    integration: "aws",
    category: "object-storage",
    displayName: "S3",
    hidesWhen: {
      kind: "storage",
      protocols: ["s3"],
      backendTypes: [],
    },
  });

  it("keeps every source when no group is given", () => {
    expect(matchesDiscoveryGroup(postgres)).toBe(true);
    expect(matchesDiscoveryGroup(iceberg)).toBe(true);
    expect(matchesDiscoveryGroup(s3)).toBe(true);
  });

  it("groups catalogs with databases", () => {
    expect(matchesDiscoveryGroup(postgres, "database")).toBe(true);
    expect(matchesDiscoveryGroup(iceberg, "database")).toBe(true);
    expect(matchesDiscoveryGroup(s3, "database")).toBe(false);
  });

  it("narrows storage to object-storage sources", () => {
    expect(matchesDiscoveryGroup(postgres, "storage")).toBe(false);
    expect(matchesDiscoveryGroup(iceberg, "storage")).toBe(false);
    expect(matchesDiscoveryGroup(s3, "storage")).toBe(true);
  });
});

describe("isDetectedSourceConnected", () => {
  const postgres = source({
    id: "postgres",
    integration: "postgres",
    category: "database",
    displayName: "PostgreSQL",
    hidesWhen: { kind: "dialect", substrings: ["postgres"] },
  });
  const emptySnapshot = {
    dialects: [] as string[],
    storageProtocols: new Set<string>(),
    storageBackendTypes: new Set<string>(),
  };

  it("does not hide a source when nothing is connected", () => {
    expect(isDetectedSourceConnected(postgres, emptySnapshot)).toBe(false);
  });

  it("hides a database suggestion when a matching dialect is live", () => {
    expect(
      isDetectedSourceConnected(postgres, {
        ...emptySnapshot,
        dialects: ["postgresql"],
      }),
    ).toBe(true);
  });

  it("does not hide a database suggestion for a different dialect", () => {
    expect(
      isDetectedSourceConnected(postgres, {
        ...emptySnapshot,
        dialects: ["mysql", "duckdb"],
      }),
    ).toBe(false);
  });

  it("hides spark suggestions for either pyspark or spark dialects", () => {
    const spark = source({
      id: "spark",
      integration: "pyspark",
      category: "catalog",
      displayName: "Spark",
      hidesWhen: { kind: "dialect", substrings: ["pyspark", "spark"] },
    });
    expect(
      isDetectedSourceConnected(spark, {
        ...emptySnapshot,
        dialects: ["spark"],
      }),
    ).toBe(true);
  });

  it("hides object storage when a matching protocol is live", () => {
    const s3 = source({
      id: "s3",
      integration: "aws",
      category: "object-storage",
      displayName: "S3",
      hidesWhen: {
        kind: "storage",
        protocols: ["s3", "cloudflare", "coreweave"],
        backendTypes: [],
      },
    });
    expect(
      isDetectedSourceConnected(s3, {
        ...emptySnapshot,
        storageProtocols: new Set(["s3"]),
      }),
    ).toBe(true);
  });

  it("hides huggingface when the backend type matches", () => {
    const hf = source({
      id: "hf",
      integration: "huggingface",
      category: "object-storage",
      displayName: "Hugging Face",
      hidesWhen: {
        kind: "storage",
        protocols: ["hf"],
        backendTypes: ["huggingface"],
      },
    });
    expect(
      isDetectedSourceConnected(hf, {
        ...emptySnapshot,
        storageBackendTypes: new Set(["huggingface"]),
      }),
    ).toBe(true);
  });

  it("does not hide when hidesWhen does not match live connections", () => {
    expect(
      isDetectedSourceConnected(
        source({
          id: "custom",
          integration: "custom",
          category: "database",
          displayName: "Custom",
          hidesWhen: { kind: "dialect", substrings: ["custom"] },
        }),
        { ...emptySnapshot, dialects: ["postgres"] },
      ),
    ).toBe(false);
  });
});
