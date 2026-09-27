import { describe, expect, it } from "vitest";
import { formatPaise } from "./money";

describe("formatPaise (POLICY §2: integer paise only, no float division)", () => {
  it("formats null/undefined as an em dash", () => {
    expect(formatPaise(null)).toBe("—");
    expect(formatPaise(undefined)).toBe("—");
  });

  it("formats zero", () => {
    expect(formatPaise(0)).toBe("₹0.00");
  });

  it("formats sub-rupee amounts", () => {
    expect(formatPaise(5)).toBe("₹0.05");
  });

  it("formats a round rupee amount", () => {
    expect(formatPaise(100)).toBe("₹1.00");
  });

  it("uses en-IN lakh/crore grouping for large amounts", () => {
    expect(formatPaise(12_345_678)).toBe("₹1,23,456.78");
  });

  it("formats a negative amount", () => {
    expect(formatPaise(-150_000)).toBe("-₹1,500.00");
  });
});
