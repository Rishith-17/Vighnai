import { describe, expect, it } from "vitest";
import {
  CONVERSATIONAL_MODE_IDS,
  MODE_IDS,
  MODE_REGISTRY,
  fromPersistedModeId,
  isConversationalMode,
  isDedicatedRuntimeMode,
  isModeId,
  toPersistedModeId,
} from "./modes";

describe("mode registry", () => {
  it("defines each canonical practice mode exactly once", () => {
    expect(MODE_IDS).toHaveLength(9);
    expect(new Set(MODE_IDS).size).toBe(MODE_IDS.length);
    expect(Object.keys(MODE_REGISTRY).sort()).toEqual([...MODE_IDS].sort());

    for (const id of MODE_IDS) {
      expect(MODE_REGISTRY[id].id).toBe(id);
      expect(MODE_REGISTRY[id].label).not.toBe("");
      expect(MODE_REGISTRY[id].intro.title).toContain(MODE_REGISTRY[id].label);
      expect(MODE_REGISTRY[id].intro.steps.length).toBeGreaterThan(0);
    }
  });

  it("keeps canonical voice-capable modes while dedicating only Mulaqat's runtime", () => {
    expect(CONVERSATIONAL_MODE_IDS).toEqual(["conversation", "interview", "confidence"]);
    expect(isConversationalMode("conversation")).toBe(true);
    expect(isConversationalMode("interview")).toBe(true);
    expect(isDedicatedRuntimeMode("interview")).toBe(true);
    expect(isDedicatedRuntimeMode("conversation")).toBe(false);
    expect(isDedicatedRuntimeMode("confidence")).toBe(false);
    expect(MODE_REGISTRY.interview.launch).toBe("screen");
    expect(MODE_REGISTRY.conversation.launch).toBe("conversation");
    expect(MODE_REGISTRY.confidence.launch).toBe("screen");
    expect(isConversationalMode("Warm-up")).toBe(false);
    expect(isConversationalMode("presentation")).toBe(false);
  });

  it("maps route IDs to persisted IDs without losing specialized modes", () => {
    expect(toPersistedModeId("resume-interview")).toBe("resume_interview");
    expect(toPersistedModeId("interview")).toBe("interview");
    expect(toPersistedModeId("project-defense")).toBe("project_defense");
    expect(fromPersistedModeId("interview")).toBe("interview");
    expect(fromPersistedModeId("resume_interview")).toBe("resume-interview");
    expect(fromPersistedModeId("project_defense")).toBe("project-defense");
    expect(fromPersistedModeId("not-a-mode")).toBeNull();
  });

  it("rejects display labels and unrelated screens as mode IDs", () => {
    expect(isModeId("Interview")).toBe(false);
    expect(isModeId("Warm-up")).toBe(false);
    expect(isModeId("Review")).toBe(false);
    expect(isModeId("home")).toBe(false);
    expect(isModeId("progress")).toBe(false);
  });
});
