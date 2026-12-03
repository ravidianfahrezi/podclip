import { describe, expect, it } from "vitest";
import {
  clampTrimRange,
  computeObjectPositionPercent,
  getActiveSubtitleState,
  groupWordsIntoChunks,
} from "./types";

describe("subtitle chunking, trim bounds, and object-position mapping", () => {
  const words = [
    { text: "Ini", start: 4.0, end: 4.5 },
    { text: "kata", start: 8.1, end: 8.4 },
    { text: "kedua", start: 8.5, end: 9.0 },
    { text: "ketiga", start: 9.1, end: 9.5 },
    { text: "keempat", start: 9.6, end: 10.0 },
  ];

  it("filters to trim window and groups into max 3-word chunks", () => {
    const chunks = groupWordsIntoChunks(words, 8.0, 20.0, 3);
    expect(chunks.map((c) => c.map((w) => w.text))).toEqual([
      ["kata", "kedua", "ketiga"],
      ["keempat"],
    ]);
  });

  it("omits blank or whitespace-only words from subtitle chunks", () => {
    const editedWords = [
      { text: "Halo", start: 1.0, end: 1.3 },
      { text: "", start: 1.35, end: 1.5 },
      { text: "   ", start: 1.55, end: 1.7 },
      { text: " dunia ", start: 1.75, end: 2.0 },
    ];
    const chunks = groupWordsIntoChunks(editedWords, 0, 10, 3);
    expect(chunks.map((c) => c.map((w) => w.text))).toEqual([["Halo", "dunia"]]);
  });

  it("breaks chunks on sentence-ending punctuation or pause > 0.6s", () => {
    const spacedWords = [
      { text: "Halo!", start: 1.0, end: 1.3 },
      { text: "Apa", start: 1.4, end: 1.7 },
      { text: "kabar", start: 2.5, end: 2.9 },
      { text: "semua?", start: 3.0, end: 3.3 },
      { text: "Baik", start: 3.4, end: 3.8 },
    ];
    const chunks = groupWordsIntoChunks(spacedWords, 0, 10, 3);
    expect(chunks.map((c) => c.map((w) => w.text))).toEqual([
      ["Halo!"],
      ["Apa"],
      ["kabar", "semua?"],
      ["Baik"],
    ]);
  });

  it("returns active chunk and active word index at currentTime", () => {
    const chunks = groupWordsIntoChunks(words, 8.0, 20.0, 3);
    const active = getActiveSubtitleState(chunks, 8.7);
    expect(active?.chunk.map((w) => w.text)).toEqual(["kata", "kedua", "ketiga"]);
    expect(active?.activeIndex).toBe(1);
    expect(getActiveSubtitleState(chunks, 15.0)).toBeNull();
  });

  it("clamps trim range to rawDuration and enforces minimum 5s", () => {
    expect(clampTrimRange(-2, 12, 30, 5)).toEqual([0, 12]);
    expect(clampTrimRange(10, 12, 30, 5)).toEqual([10, 15]);
    expect(clampTrimRange(28, 32, 30, 5)).toEqual([25, 30]);
    expect(clampTrimRange(0, 2, 3, 5)).toEqual([0, 3]);
  });

  it("maps auto_crop_x to CSS object-position via (x - c/2) / (1 - c)", () => {
    const c = (1080 * 9) / 16 / 1920;
    expect(computeObjectPositionPercent(c / 2, 1920, 1080)).toBeCloseTo(0, 3);
    expect(computeObjectPositionPercent(0.5, 1920, 1080)).toBeCloseTo(50, 3);
    expect(computeObjectPositionPercent(1 - c / 2, 1920, 1080)).toBeCloseTo(100, 3);
    expect(computeObjectPositionPercent(0.25, 1920, 1080)).toBeCloseTo(
      ((0.25 - c / 2) / (1 - c)) * 100,
      3,
    );
    expect(computeObjectPositionPercent(0.2, 1080, 1920)).toBe(50);
  });
});
