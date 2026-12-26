export const DECIMAL_SCALE = 10_000n;
export const DECIMAL_PLACES = 4;

const DECIMAL_PATTERN = /^(-)?(\d+)(?:\.(\d{1,4}))?$/;

/**
 * Parse a decimal string (up to 4 fractional digits) into scaled BigInt (x 10^4).
 * Strictly rejects scientific notation, commas, whitespace-only, and >4 decimal places.
 * Never uses JS Number / IEEE-754 float math.
 */
export function parseDecimal4(raw: string): bigint {
  const trimmed = raw.trim();
  if (!trimmed) {
    throw new Error("Amount is required.");
  }
  const match = DECIMAL_PATTERN.exec(trimmed);
  if (!match) {
    throw new Error(
      `Invalid decimal amount "${trimmed}". Use up to 4 decimal places (e.g. 100.0000).`,
    );
  }
  const sign = match[1] === "-" ? -1n : 1n;
  const wholePart = BigInt(match[2]);
  const fracStr = (match[3] ?? "").padEnd(DECIMAL_PLACES, "0");
  const fracPart = BigInt(fracStr);
  return sign * (wholePart * DECIMAL_SCALE + fracPart);
}

/**
 * Parse a strictly non-negative decimal string (e.g. initial_balance or leg magnitude).
 */
export function parseNonNegativeDecimal4(raw: string): bigint {
  const value = parseDecimal4(raw);
  if (value < 0n) {
    throw new Error("Amount cannot be negative.");
  }
  return value;
}

/**
 * Non-throwing parser that returns null on invalid input.
 */
export function tryParseDecimal4(raw: string): bigint | null {
  try {
    return parseDecimal4(raw);
  } catch {
    return null;
  }
}

/**
 * Format a scaled BigInt back into an exact 4-decimal-place string (e.g. "1234.5600").
 */
export function formatDecimal4(scaled: bigint): string {
  const isNegative = scaled < 0n;
  const absVal = isNegative ? -scaled : scaled;
  const whole = absVal / DECIMAL_SCALE;
  const frac = (absVal % DECIMAL_SCALE).toString().padStart(DECIMAL_PLACES, "0");
  return `${isNegative ? "-" : ""}${whole.toString()}.${frac}`;
}

/**
 * Format a scaled BigInt with explicit sign prefix for non-zero values (+ / -).
 */
export function formatSignedDecimal4(scaled: bigint): string {
  const formatted = formatDecimal4(scaled);
  return scaled > 0n ? `+${formatted}` : formatted;
}

/**
 * Format a decimal string from the API safely using BigInt arithmetic.
 */
export function normalizeDecimal4String(raw: string | undefined | null): string {
  if (raw == null || raw === "") return "0.0000";
  const parsed = tryParseDecimal4(raw);
  return parsed === null ? raw : formatDecimal4(parsed);
}

/**
 * Sum scaled BigInt monetary amounts with zero rounding error.
 */
export function sumDecimal4(values: readonly bigint[]): bigint {
  let total = 0n;
  for (const v of values) {
    total += v;
  }
  return total;
}

/**
 * Verify exact double-entry invariant: sum(legs) === 0n.
 */
export function isZeroSum(values: readonly bigint[]): boolean {
  return sumDecimal4(values) === 0n;
}

export function isStrictlyPositive(scaled: bigint): boolean {
  return scaled > 0n;
}

export function isStrictlyNegative(scaled: bigint): boolean {
  return scaled < 0n;
}
