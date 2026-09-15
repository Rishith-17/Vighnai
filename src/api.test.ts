import { afterEach, describe, expect, it, vi } from "vitest";
import {
  abandonFundamentals,
  endAdaptiveInterview,
  finishFundamentals,
  getFundamentalsState,
  saveFundamentalsVocabulary,
  sendAudioMessage,
  sendFundamentalsSpeech,
  startAdaptiveInterview,
  retrySocialMoment,
  startPresentation,
  startSession,
  startHonsla,
  saveHonslaScript,
  enterHonslaPractice,
  abandonHonsla,
  sendHonslaRecording,
  type AdaptiveInterviewSetup,
} from "./api";
import { resetTelemetryForTests, setTelemetrySinkForTests } from "./telemetry";

afterEach(() => {
  vi.unstubAllGlobals();
  resetTelemetryForTests();
});

describe("API milestone telemetry", () => {
  it("rejects malformed generic session starts", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }));

    await expect(startSession("conversation")).rejects.toThrow("valid session_id");
  });

  it("does not record a specialized start for a malformed 2xx body", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }));

    await expect(startPresentation(1, "full")).rejects.toThrow("valid session_id");
    expect(sink).not.toHaveBeenCalled();
  });

  it("does not complete a Social retry when speech was not recognized", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        user_text: "",
        original_user_line: "Original",
        new_user_line: "",
        better: false,
        improvement_note: "",
        skill: "Conversation Flow",
      }),
    }));

    await retrySocialMoment(4, new Blob(["voice"]), "Hello", "Original");

    expect(sink).not.toHaveBeenCalled();
  });
});

describe("session start attribution", () => {
  it("preserves the controlled launch source for specialized modes", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ session_id: 9 }),
    }));

    await startPresentation(1, "full", undefined, "daily_plan");

    expect(sink).toHaveBeenCalledWith({
      schema_version: 1,
      event_name: "session_started",
      mode: "presentation",
      source: "daily_plan",
    });
  });
});

const validAdaptiveSetup: AdaptiveInterviewSetup = {
  interview_type: "behavioral",
  role_family: "software",
  target_role: "Frontend Engineer",
  seniority: "mid",
  duration: 20,
  difficulty: 3,
};

describe("adaptive interview API", () => {
  it("validates full interview duration before starting", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(startAdaptiveInterview({
      ...validAdaptiveSetup,
      interview_type: "full",
      duration: 10,
    })).rejects.toThrow("at least 20 minutes");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("validates the start capability before recording telemetry", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ session_id: 21, access_token: "" }),
    }));

    await expect(startAdaptiveInterview(validAdaptiveSetup, "section"))
      .rejects.toThrow("invalid interview access token");
    expect(sink).not.toHaveBeenCalled();
  });

  it("starts the adaptive interview and preserves telemetry attribution", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ session_id: 21, access_token: "secret-capability" }),
    });
    setTelemetrySinkForTests(sink);
    vi.stubGlobal("fetch", fetchMock);

    await startAdaptiveInterview(validAdaptiveSetup, "coach");

    expect(fetchMock).toHaveBeenCalledWith("/api/interview/start", expect.objectContaining({
      method: "POST",
      body: JSON.stringify(validAdaptiveSetup),
    }));
    expect(sink).toHaveBeenCalledWith({
      schema_version: 1,
      event_name: "session_started",
      mode: "interview",
      source: "coach",
    });
  });

  it("routes interview audio with its capability and unique turn ID", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ user_text: "My answer", response_text: "Next question", audio_base64: "" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("turn-123") });

    await sendAudioMessage(new Blob(["voice"]), 21, "interview", "secret-capability");

    expect(fetchMock).toHaveBeenCalledWith("/api/interview/message", expect.objectContaining({ method: "POST" }));
    const request = fetchMock.mock.calls[0][1] as RequestInit;
    const body = request.body as FormData;
    expect(body.get("session_id")).toBe("21");
    expect(body.get("client_turn_id")).toBe("turn-123");
    expect(body.has("access_token")).toBe(false);
    expect(new Headers(request.headers).get("X-Session-Capability")).toBe("secret-capability");
    expect(body.has("mode")).toBe(false);
  });

  it("retries a transient interview failure with the same turn ID", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
        json: async () => ({ detail: "Temporary response failure" }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ user_text: "My answer", response_text: "Next question", audio_base64: "" }),
      });
    vi.stubGlobal("fetch", fetchMock);

    await sendAudioMessage(
      new Blob(["voice"]),
      21,
      "interview",
      "secret-capability",
      "stable-turn-123",
    );

    const messageCalls = fetchMock.mock.calls.filter(([url]) => url === "/api/interview/message");
    expect(messageCalls).toHaveLength(2);
    for (const call of messageCalls) {
      const body = (call[1] as RequestInit).body as FormData;
      expect(body.get("client_turn_id")).toBe("stable-turn-123");
    }
  });

  it("keeps generic audio on the conversation endpoint with a replay-safe turn ID", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ user_text: "Hello", response_text: "Hi", audio_base64: "" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("conversation-turn-1") });

    await sendAudioMessage(new Blob(["voice"]), "opaque-conversation-8", "conversation");

    expect(fetchMock).toHaveBeenCalledWith("/api/conversation/message", expect.objectContaining({ method: "POST" }));
    const body = fetchMock.mock.calls[0][1].body as FormData;
    expect(body.get("mode")).toBe("conversation");
    expect(body.get("session_id")).toBe("opaque-conversation-8");
    // Conversation turns are now idempotent, so a retry can never double-count.
    expect(body.get("client_turn_id")).toBe("conversation-turn-1");
    expect(body.has("access_token")).toBe(false);
  });

  it("retries a transient conversation turn with the same turn ID", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({ detail: "Temporary" }) })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ user_text: "Hello", response_text: "Hi", audio_base64: "" }),
      });
    vi.stubGlobal("fetch", fetchMock);

    await sendAudioMessage(new Blob(["voice"]), "opaque-conversation-8", "conversation", undefined, "stable-turn");

    const calls = fetchMock.mock.calls.filter(([url]) => url === "/api/conversation/message");
    expect(calls).toHaveLength(2);
    expect(calls[1][1].body).toBe(calls[0][1].body);
    expect((calls[0][1].body as FormData).get("client_turn_id")).toBe("stable-turn");
  });

  it("sends the session capability separately from account authorization and propagates the truthful 422 detail", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 422,
      json: async () => ({ detail: "Complete at least two substantive answers before generating a report." }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(endAdaptiveInterview(21, "secret-capability"))
      .rejects.toThrow("Complete at least two substantive answers before generating a report.");
    expect(fetchMock).toHaveBeenCalledWith("/api/interview/21/end", {
      method: "POST",
      headers: { "X-Session-Capability": "secret-capability" },
    });
  });

  it("never sends Mulaqat through generic session start", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(startSession("interview")).rejects.toThrow("dedicated interview runtime");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("fundamentals API", () => {
  const segmentResponse = {
    recorded: true,
    word_count: 4,
    duration_seconds: 2,
    words_per_minute: 120,
    pace_verdict: "good",
    filler_count: 0,
    user_text: "A clear short answer",
    client_section_id: "section-123",
    replayed: false,
  };

  it("retries a 5xx once with the same caller-supplied section ID and FormData", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({ detail: "Temporary" }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => segmentResponse });
    vi.stubGlobal("fetch", fetchMock);

    await sendFundamentalsSpeech(new Blob(["voice"]), 12, "section-123");

    const messageCalls = fetchMock.mock.calls.filter(([url]) => url === "/api/fundamentals/message");
    expect(messageCalls).toHaveLength(2);
    const firstBody = messageCalls[0][1].body as FormData;
    const secondBody = messageCalls[1][1].body as FormData;
    expect(secondBody).toBe(firstBody);
    expect(firstBody.get("client_section_id")).toBe("section-123");
    expect(firstBody.get("session_id")).toBe("12");
    expect(firstBody.get("audio")).toBeInstanceOf(Blob);
  });

  it("generates the section ID once and reuses it after a network failure", async () => {
    const randomUUID = vi.fn().mockReturnValue("generated-section-456");
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new TypeError("network unavailable"))
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => segmentResponse });
    vi.stubGlobal("crypto", { randomUUID });
    vi.stubGlobal("fetch", fetchMock);

    await sendFundamentalsSpeech(new Blob(["voice"]), 14);

    expect(randomUUID).toHaveBeenCalledTimes(1);
    const messageCalls = fetchMock.mock.calls.filter(([url]) => url === "/api/fundamentals/message");
    expect(messageCalls).toHaveLength(2);
    const firstBody = messageCalls[0][1].body as FormData;
    expect(messageCalls[1][1].body).toBe(firstBody);
    expect(firstBody.get("client_section_id")).toBe("generated-section-456");
  });

  it("does not retry a non-transient 4xx response", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 422,
      json: async () => ({ detail: "Invalid recording" }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(sendFundamentalsSpeech(new Blob(["voice"]), 12, "section-bad"))
      .rejects.toThrow("Invalid recording");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("preserves opaque IDs across upload, recovery, finish, and abandon", async () => {
    const fetchMock = vi.fn().mockImplementation(async (input: string) => {
      if (input.endsWith("/message")) {
        return { ok: true, status: 200, json: async () => segmentResponse };
      }
      if (input.endsWith("/state")) {
        return { ok: true, status: 200, json: async () => ({
          session_id: "opaque-aadhar-37", status: "active", prompt: "Prompt",
          transcript: [], metrics: {}, section_count: 0, report: null,
        }) };
      }
      if (input.endsWith("/finish")) {
        return { ok: true, status: 200, json: async () => ({
          session_id: "opaque-aadhar-37", mode: "fundamentals", overall_score: 75,
          category_scores: {}, top_actions: [], strengths: [], confidence_note: "", summary: "",
        }) };
      }
      if (input.endsWith("/abandon")) {
        return { ok: true, status: 200, json: async () => ({
          session_id: "opaque-aadhar-37", status: "abandoned", report: null,
        }) };
      }
      return { ok: true, status: 204, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", fetchMock);

    await sendFundamentalsSpeech(new Blob(["voice"]), "opaque-aadhar-37", "section-opaque");
    await getFundamentalsState("opaque-aadhar-37");
    await finishFundamentals("opaque-aadhar-37");
    await abandonFundamentals("opaque-aadhar-37");

    const fundamentalsCalls = fetchMock.mock.calls.filter(([url]) => String(url).startsWith("/api/fundamentals/"));
    expect((fundamentalsCalls[0][1].body as FormData).get("session_id")).toBe("opaque-aadhar-37");
    expect(fundamentalsCalls.map(([url]) => url)).toEqual([
      "/api/fundamentals/message",
      "/api/fundamentals/opaque-aadhar-37/state",
      "/api/fundamentals/opaque-aadhar-37/finish",
      "/api/fundamentals/opaque-aadhar-37/abandon",
    ]);
  });

  it("posts an explicit vocabulary card and returns duplicate-safe save state", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 7, word: "articulate", saved: false, already_saved: true }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const card = {
      source_type: "topic_term" as const,
      original_phrase: "say clearly",
      suggested_term: "articulate",
      simple_meaning: "express clearly",
      relevance: "Useful for describing communication",
      topic_example: "I articulated the trade-offs.",
      usage_warning: "Use for expression, not pronunciation.",
    };

    const result = await saveFundamentalsVocabulary(card);

    expect(result.already_saved).toBe(true);
    expect(fetchMock).toHaveBeenCalledWith("/api/fundamentals/vocabulary", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(card),
    });
  });
});


describe("Tark API", () => {
  it("sends the presentation session ID in multipart form data and reuses a stable turn ID", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({ detail: "Temporary" }) })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ user_text: "My project explanation", response_text: "", audio_base64: "" }),
      });
    vi.stubGlobal("fetch", fetchMock);

    await import("./api").then(({ sendProjectPresentation }) => sendProjectPresentation(
      new Blob(["voice"]),
      "opaque-tark-37",
      "tark-capability",
      "presentation-turn-1",
    ));

    const calls = fetchMock.mock.calls.filter(([url]) => url === "/api/project-defense/message");
    expect(calls).toHaveLength(2);
    const firstBody = (calls[0][1] as RequestInit).body as FormData;
    const secondBody = (calls[1][1] as RequestInit).body as FormData;
    expect(secondBody).toBe(firstBody);
    expect(firstBody.get("session_id")).toBe("opaque-tark-37");
    expect(firstBody.get("client_turn_id")).toBe("presentation-turn-1");
    expect(firstBody.has("access_token")).toBe(false);
    expect(new Headers((calls[0][1] as RequestInit).headers).get("X-Session-Capability")).toBe("tark-capability");
    expect(firstBody.get("audio")).toBeInstanceOf(Blob);
  });
});


describe("Honsla rehearsal API", () => {
  it("starts through the dedicated Honsla endpoint and preserves source attribution", async () => {
    const sink = vi.fn().mockResolvedValue(undefined);
    setTelemetrySinkForTests(sink);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ session_id: "opaque-honsla-session", stage_format: "speech", selected_language: "english", practice_path: "direct_speaking", languages: [], max_script_bytes: 16000 }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await startHonsla({ stage_format: "speech", selected_language: "english", practice_path: "direct_speaking" }, "section");

    expect(fetchMock).toHaveBeenCalledWith("/api/honsla/start", expect.objectContaining({ method: "POST" }));
    expect(sink).toHaveBeenCalledWith({ schema_version: 1, event_name: "session_started", mode: "confidence", source: "section" });
  });

  it("retries a transient recording failure with the same section identity", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 503, json: async () => ({ detail: "Temporary" }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ recorded: true, user_text: "A clear rehearsal take", client_section_id: "take-9", replayed: false, metrics: {}, pronunciation_evidence: { eligibility: "unsupported", status: "unsupported", source: null } }) });
    vi.stubGlobal("fetch", fetchMock);

    await sendHonslaRecording(new Blob(["voice"]), 44, "take-9");

    const calls = fetchMock.mock.calls.filter(([url]) => url === "/api/honsla/message");
    expect(calls).toHaveLength(2);
    const firstBody = (calls[0][1] as RequestInit).body as FormData;
    expect(calls[1][1].body).toBe(firstBody);
    expect(firstBody.get("session_id")).toBe("44");
    expect(firstBody.get("client_section_id")).toBe("take-9");
  });

  it("preserves opaque IDs and client operation keys for mutable calls", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ script: "Welcome", source: "own_script", rehearsal_phase: "practice_workspace", status: "abandoned", report: null }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await saveHonslaScript("opaque.session-1", "Welcome", "save-op-1");
    await enterHonslaPractice("opaque.session-1", "phase-op-1");
    await abandonHonsla("opaque.session-1");

    const saveBody = JSON.parse((fetchMock.mock.calls[0][1] as RequestInit).body as string);
    expect(saveBody).toEqual({ text: "Welcome", client_operation_id: "save-op-1" });
    expect(fetchMock.mock.calls[1][0]).toBe("/api/honsla/opaque.session-1/enter-practice?client_operation_id=phase-op-1");
    expect(fetchMock.mock.calls[2][0]).toBe("/api/honsla/opaque.session-1/abandon");
  });
});
