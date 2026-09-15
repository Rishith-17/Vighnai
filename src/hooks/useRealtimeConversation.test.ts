import { describe, expect, it } from "vitest";
import { shouldSubmitStoppedRecording } from "./useRealtimeConversation";

describe("realtime recorder stop policy", () => {
  it("discards inactive Mulaqat capture but preserves generic mode flushing", () => {
    expect(shouldSubmitStoppedRecording("interview", false)).toBe(false);
    expect(shouldSubmitStoppedRecording("conversation", false)).toBe(true);
    expect(shouldSubmitStoppedRecording("confidence", false)).toBe(true);
    expect(shouldSubmitStoppedRecording("interview", true)).toBe(true);
  });
});
