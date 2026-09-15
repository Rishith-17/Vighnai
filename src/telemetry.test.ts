import { afterEach, describe, expect, it, vi } from "vitest";
import {
  resetTelemetryForTests,
  sanitizeTelemetryEvent,
  setTelemetrySinkForTests,
  trackFirstTurn,
  trackTelemetry,
  type TelemetryEvent,
} from "./telemetry";

afterEach(() => resetTelemetryForTests());

describe("privacy-safe telemetry", () => {
  it("serializes only explicitly allowed dimensions", () => {
    const unsafe = {
      event_name: "recommendation_selected",
      mode: "conversation",
      source: "coach",
      transcript: "private conversation",
      topic: "a user-derived topic",
      name: "Private Name",
      session_id: 42,
    } as unknown as TelemetryEvent;

    expect(sanitizeTelemetryEvent(unsafe)).toEqual({
      schema_version: 1,
      event_name: "recommendation_selected",
      mode: "conversation",
      source: "coach",
    });
  });

  it("sends a valid event to the configured first-party sink", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);

    await trackTelemetry({ event_name: "session_started", mode: "interview", source: "section" });

    expect(sink).toHaveBeenCalledOnce();
    expect(sink).toHaveBeenCalledWith({
      schema_version: 1,
      event_name: "session_started",
      mode: "interview",
      source: "section",
    });
  });

  it("counts only the first non-empty user turn for a local session key", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);

    await trackFirstTurn("conversation", "conversation:12", "   ");
    await trackFirstTurn("conversation", "conversation:12", "Hello there");
    await trackFirstTurn("conversation", "conversation:12", "Second turn");
    await trackFirstTurn("conversation", "conversation:13", "Another session");

    expect(sink).toHaveBeenCalledTimes(2);
    expect(sink.mock.calls[0][0]).toEqual({
      schema_version: 1,
      event_name: "first_turn",
      mode: "conversation",
    });
  });

  it("does not surface telemetry failures to the practice flow", async () => {
    setTelemetrySinkForTests(vi.fn().mockRejectedValue(new Error("offline")));
    await expect(
      trackTelemetry({ event_name: "report_opened", mode: "social" }),
    ).resolves.toBeUndefined();
  });
});

describe("event-specific dimensions", () => {
  it("drops dimensions that do not belong to the selected event", () => {
    const retryWithExtras = {
      event_name: "retry_completed",
      mode: "social",
      source: "section",
      outcome: "offline",
    } as unknown as TelemetryEvent;
    const onboardingWithExtras = {
      event_name: "onboarding_completed",
      outcome: "persisted",
      mode: "conversation",
      source: "direct",
    } as unknown as TelemetryEvent;

    expect(sanitizeTelemetryEvent(retryWithExtras)).toEqual({
      schema_version: 1,
      event_name: "retry_completed",
      mode: "social",
    });
    expect(sanitizeTelemetryEvent(onboardingWithExtras)).toEqual({
      schema_version: 1,
      event_name: "onboarding_completed",
      outcome: "persisted",
    });
  });
});
