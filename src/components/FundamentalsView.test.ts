import { describe, expect, it } from "vitest";

import { ApiError } from "../api";
import { isTerminalFundamentalsRecoveryFailure } from "./FundamentalsView";

describe("Fundamentals recovery boundaries", () => {
  it("clears recovery only after a definitive owner-scoped miss", () => {
    expect(isTerminalFundamentalsRecoveryFailure(new ApiError("Missing", 404))).toBe(true);
    expect(isTerminalFundamentalsRecoveryFailure(new ApiError("Unauthorized", 401))).toBe(false);
    expect(isTerminalFundamentalsRecoveryFailure(new ApiError("Temporary", 503))).toBe(false);
    expect(isTerminalFundamentalsRecoveryFailure(new TypeError("network unavailable"))).toBe(false);
  });
});
