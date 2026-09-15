import { describe, expect, it } from "vitest";
import { ApiError } from "../api";
import {
  isTerminalInterviewRecoveryFailure,
  parseInterviewRecoveryMetadata,
} from "./InterviewView";

const validMetadata = {
  setup: {
    interview_type: "behavioral",
    role_family: "software",
    target_role: "Frontend Engineer",
    seniority: "mid",
    duration: 20,
    difficulty: 3,
  },
  blueprint: {
    schema_version: 1,
    interview_type: "behavioral",
    role_family: "software",
    target_role: "Frontend Engineer",
    seniority: "mid",
    duration_minutes: 20,
    initial_difficulty: 3,
    total_turn_budget: 8,
    max_probes: 2,
    role_competencies: ["technical_depth"],
    rounds: [{
      id: "behavioral",
      label: "Behavioral",
      objectives: ["ownership"],
      turn_budget: 8,
      duration_minutes: 20,
      max_probes: 2,
    }],
    spoken_only: true,
  },
  started_at: 1_700_000_000_000,
};

describe("Mulaqat recovery boundaries", () => {
  it("accepts complete metadata and rejects malformed or invalid shapes", () => {
    expect(parseInterviewRecoveryMetadata(JSON.stringify(validMetadata)).started_at)
      .toBe(validMetadata.started_at);
    expect(() => parseInterviewRecoveryMetadata("not-json")).toThrow(SyntaxError);
    expect(() => parseInterviewRecoveryMetadata("{}"))
      .toThrow("Stored interview recovery data is invalid");
  });

  it("clears only terminal recovery failures", () => {
    expect(isTerminalInterviewRecoveryFailure(new ApiError("Forbidden", 403))).toBe(true);
    expect(isTerminalInterviewRecoveryFailure(new ApiError("Missing", 404))).toBe(true);
    expect(isTerminalInterviewRecoveryFailure(new SyntaxError("invalid storage"))).toBe(true);
    expect(isTerminalInterviewRecoveryFailure(new ApiError("Temporary", 503))).toBe(false);
    expect(isTerminalInterviewRecoveryFailure(new TypeError("network failed"))).toBe(false);
  });
});
