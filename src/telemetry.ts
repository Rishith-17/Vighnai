import { isModeId, type ModeId } from "./modes";
import { apiFetch } from "./lib/apiClient";

// Keep telemetry on the same browser origin in development so Vite can proxy it
// to the private local backend. A hosted app can set an explicit API base URL.
const IS_TEST_RUNTIME = import.meta.env.MODE === "test";
const TELEMETRY_URL = `${IS_TEST_RUNTIME ? "" : (import.meta.env.VITE_API_BASE_URL ?? "")}/api/telemetry/events`;
const EVENT_NAMES = [
  "onboarding_completed",
  "recommendation_selected",
  "session_started",
  "first_turn",
  "session_completed",
  "report_opened",
  "retry_selected",
  "retry_completed",
] as const;
const SOURCES = ["coach", "coach_fallback", "daily_plan", "section", "direct"] as const;

export type TelemetryEventName = (typeof EVENT_NAMES)[number];
export type TelemetrySource = (typeof SOURCES)[number];
export type SessionStartSource = TelemetrySource;
export type OnboardingOutcome = "persisted" | "offline";

export type TelemetryEvent =
  | { event_name: "onboarding_completed"; outcome: OnboardingOutcome }
  | {
      event_name: "recommendation_selected";
      mode: ModeId;
      source: "coach" | "coach_fallback" | "daily_plan";
    }
  | {
      event_name: "session_started";
      mode: ModeId;
      source: SessionStartSource;
    }
  | {
      event_name: "first_turn" | "session_completed" | "report_opened";
      mode: ModeId;
    }
  | { event_name: "retry_selected" | "retry_completed"; mode: ModeId };

export interface TelemetryPayload {
  schema_version: 1;
  event_name: TelemetryEventName;
  mode?: ModeId;
  source?: TelemetrySource;
  outcome?: OnboardingOutcome;
}

type TelemetrySink = (payload: TelemetryPayload) => Promise<void>;

async function firstPartySink(payload: TelemetryPayload): Promise<void> {
  const response = await apiFetch(TELEMETRY_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error("Telemetry was not accepted");
}

let telemetrySink: TelemetrySink = firstPartySink;
const firstTurnKeys = new Set<string>();
const onceKeys = new Set<string>();

export function sanitizeTelemetryEvent(event: TelemetryEvent): TelemetryPayload {
  const candidate = event as TelemetryEvent & Record<string, unknown>;
  if (!(EVENT_NAMES as readonly unknown[]).includes(candidate.event_name)) {
    throw new Error("Unsupported telemetry event");
  }

  const payload: TelemetryPayload = {
    schema_version: 1,
    event_name: candidate.event_name,
  };

  if (candidate.event_name === "onboarding_completed") {
    if (candidate.outcome === "persisted" || candidate.outcome === "offline") {
      payload.outcome = candidate.outcome;
    }
    return payload;
  }

  if (isModeId(candidate.mode)) payload.mode = candidate.mode;
  if (
    candidate.event_name === "recommendation_selected"
    && typeof candidate.source === "string"
    && (["coach", "coach_fallback", "daily_plan"] as const).includes(
      candidate.source as "coach" | "coach_fallback" | "daily_plan",
    )
  ) {
    payload.source = candidate.source as TelemetrySource;
  } else if (
    candidate.event_name === "session_started"
    && typeof candidate.source === "string"
    && (SOURCES as readonly string[]).includes(candidate.source)
  ) {
    payload.source = candidate.source as TelemetrySource;
  }

  return payload;
}

export async function trackTelemetry(event: TelemetryEvent): Promise<void> {
  try {
    await telemetrySink(sanitizeTelemetryEvent(event));
  } catch {
    // Product telemetry must never interrupt practice.
  }
}

export async function trackFirstTurn(mode: ModeId, localSessionKey: string, userText: string): Promise<void> {
  if (!userText.trim() || firstTurnKeys.has(localSessionKey)) return;
  firstTurnKeys.add(localSessionKey);
  await trackTelemetry({ event_name: "first_turn", mode });
}

export async function trackTelemetryOnce(
  localKey: string,
  event: TelemetryEvent,
): Promise<void> {
  if (onceKeys.has(localKey)) return;
  onceKeys.add(localKey);
  await trackTelemetry(event);
}

export function setTelemetrySinkForTests(sink: TelemetrySink): void {
  telemetrySink = sink;
}

export function resetTelemetryForTests(): void {
  telemetrySink = firstPartySink;
  firstTurnKeys.clear();
  onceKeys.clear();
}
