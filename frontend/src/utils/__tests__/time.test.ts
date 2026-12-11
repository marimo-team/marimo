/* Copyright 2026 Marimo. All rights reserved. */
import { describe, expect, it } from "vitest";
import { formatDuration, type Milliseconds, type Seconds, Time } from "../time";

describe("Time class", () => {
  describe("fromMilliseconds", () => {
    it("should create a Time instance from milliseconds", () => {
      const ms: Milliseconds = 1000 as Milliseconds;
      const time = Time.fromMilliseconds(ms);
      expect(time).toBeInstanceOf(Time);
      expect(time.toMilliseconds()).toBe(ms);
    });

    it("should return null when null is passed", () => {
      const time = Time.fromMilliseconds(null);
      expect(time).toBeNull();
    });
  });

  describe("fromSeconds", () => {
    it("should create a Time instance from seconds", () => {
      const s: Seconds = 1 as Seconds;
      const time = Time.fromSeconds(s);
      expect(time).toBeInstanceOf(Time);
      expect(time.toSeconds()).toBe(s);
    });

    it("should return null when null is passed", () => {
      const time = Time.fromSeconds(null);
      expect(time).toBeNull();
    });
  });

  describe("now", () => {
    it("should create a Time instance representing the current time", () => {
      const before = Date.now();
      const time = Time.now();
      const after = Date.now();
      expect(time.toMilliseconds()).toBeGreaterThanOrEqual(before);
      expect(time.toMilliseconds()).toBeLessThanOrEqual(after);
    });
  });

  describe("toMilliseconds", () => {
    it("should return the time in milliseconds", () => {
      const ms = 1500 as Milliseconds;
      // @ts-expect-error Directly using the private constructor for testing
      const time = new Time(ms);
      expect(time.toMilliseconds()).toBe(ms);
    });
  });

  describe("toSeconds", () => {
    it("should return the time in seconds", () => {
      const ms = 3000 as Milliseconds;
      // @ts-expect-error Directly using the private constructor for testing
      const time = new Time(ms);
      expect(time.toSeconds()).toBe(3);
    });
  });
});

describe("formatDuration", () => {
  it.each([
    [200, "1s"],
    [8_400, "8s"],
    [60_000, "1m"],
    [65_000, "1m 5s"],
    [3_600_000, "1h"],
    [3_780_000, "1h 3m"],
  ])("%d ms → %s", (ms, expected) => {
    expect(formatDuration(ms)).toBe(expected);
  });
});
