import { describe, expect, it } from "vitest";
import { ApiError, normalizeApiError } from "../lib/api";

describe("normalizeApiError", () => {
  it("normalizes FastAPI detail string and preserves status", () => {
    const err = normalizeApiError(409, { detail: "TRANSACTION_ALREADY_REVERSED" });
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(409);
    expect(err.message).toBe("TRANSACTION_ALREADY_REVERSED");
  });

  it("normalizes structured RequestValidationError payload", () => {
    const err = normalizeApiError(422, {
      error: {
        code: "VALIDATION_ERROR",
        message: "The request body or parameters failed validation.",
        details: [
          {
            loc: ["body", "target_url"],
            msg: "Value error, Webhook target URL '127.0.0.1' is forbidden.",
          },
        ],
      },
    });
    expect(err.status).toBe(422);
    expect(err.code).toBe("VALIDATION_ERROR");
    expect(err.details).toHaveLength(1);
    expect(err.message).toContain("target_url:");
    expect(err.message).toContain("127.0.0.1");
  });

  it("normalizes 503 readiness degraded detail object", () => {
    const err = normalizeApiError(503, {
      detail: { status: "degraded", postgres: "ok", redis: "unavailable" },
    });
    expect(err.status).toBe(503);
    expect(err.message).toContain("degraded");
    expect(err.message).toContain("redis=unavailable");
  });

  it("handles plain text and empty bodies cleanly", () => {
    expect(normalizeApiError(502, "Bad Gateway").message).toBe("Bad Gateway");
    expect(normalizeApiError(500, null).message).toBe("Request failed with HTTP 500.");
  });
});
