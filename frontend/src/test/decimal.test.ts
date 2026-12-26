import { describe, expect, it } from "vitest";
import {
  formatDecimal4,
  formatSignedDecimal4,
  isZeroSum,
  parseDecimal4,
  parseNonNegativeDecimal4,
  sumDecimal4,
  tryParseDecimal4,
} from "../lib/decimal";

describe("decimal.ts — BigInt 4-decimal fixed-point math", () => {
  it("computes 0.1000 + 0.2000 === 0.3000 with zero float drift", () => {
    const sum = sumDecimal4([parseDecimal4("0.1000"), parseDecimal4("0.2000")]);
    expect(sum).toBe(3000n);
    expect(formatDecimal4(sum)).toBe("0.3000");
    expect(isZeroSum([parseDecimal4("0.1"), parseDecimal4("0.2"), parseDecimal4("-0.3")])).toBe(true);
  });

  it("handles large 18,4 ledger values without precision loss", () => {
    const a = parseDecimal4("999999999999.9999");
    const b = parseDecimal4("0.0001");
    expect(formatDecimal4(sumDecimal4([a, b]))).toBe("1000000000000.0000");
    expect(isZeroSum([a, -a])).toBe(true);
  });

  it("rejects invalid formats, scientific notation, commas, and >4 decimal places", () => {
    expect(() => parseDecimal4("")).toThrow();
    expect(() => parseDecimal4("   ")).toThrow();
    expect(() => parseDecimal4("1e5")).toThrow();
    expect(() => parseDecimal4("1,000.00")).toThrow();
    expect(() => parseDecimal4("10.12345")).toThrow();
    expect(() => parseDecimal4("abc")).toThrow();
    expect(tryParseDecimal4("10.12345")).toBeNull();
  });

  it("rejects negative values in parseNonNegativeDecimal4", () => {
    expect(parseNonNegativeDecimal4("0.0000")).toBe(0n);
    expect(parseNonNegativeDecimal4("42.5")).toBe(425000n);
    expect(() => parseNonNegativeDecimal4("-0.0001")).toThrow("cannot be negative");
  });

  it("formats signed values cleanly", () => {
    expect(formatSignedDecimal4(parseDecimal4("12.5"))).toBe("+12.5000");
    expect(formatSignedDecimal4(parseDecimal4("-12.5"))).toBe("-12.5000");
    expect(formatSignedDecimal4(0n)).toBe("0.0000");
  });
});
