/**
 * Real-time Conversation View
 * 
 * - One click to start → mic stays open
 * - VAD detects speech automatically
 * - AI responds when you pause
 * - Continuous loop: Listen → Speak → AI responds → Listen again
 * - Click End to stop
 */

import { useRef, useEffect, useState } from "react";
import { useRealtimeConversation, ConversationState } from "../hooks/useRealtimeConversation";
import { MODE_REGISTRY, type ConversationalModeId } from "../modes";
import { trackTelemetry, type SessionStartSource } from "../telemetry";
import { ModeIntro } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";

interface ConversationViewProps {
  sessionId: number | string | null;
  mode: ConversationalModeId;
  launchSource: SessionStartSource;
  onEnd: () => void;
}

export function ConversationView({ sessionId, mode, launchSource, onEnd }: ConversationViewProps) {
  const { state, transcript, audioLevel, error, start, stop } = useRealtimeConversation({
    sessionId,
    mode,
    silenceThreshold: 1500,
    minRecordingTime: 600,
  });

  const [showIntro, setShowIntro] = useState(true);
  const transcriptEndRef = useRef<HTMLDivElement>(null);

  // Auto-scroll transcript
  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [transcript]);

  function handleEnd() {
    stop();
    onEnd();
  }

  const modeDefinition = MODE_REGISTRY[mode];

  // Intro / "how it works" screen first.
  if (showIntro) {
    return (
      <ModeIntro
        content={modeDefinition.intro}
        accent={modeDefinition.accent}
        onExit={onEnd}
        onStart={() => {
          if (sessionId !== null) {
            void trackTelemetry({ event_name: "session_started", mode, source: launchSource });
          }
          setShowIntro(false);
          start();
        }}
      />
    );
  }

  const hasTranscript = transcript.length > 0;

  return (
    <div className="live-view">
      {/* Header */}
      <div className="live-header">
        <div className="live-header-left">
          <h2>{modeDefinition.label}</h2>
          <StatusIndicator state={state} />
        </div>
        <button className="end-btn" onClick={handleEnd}>End Session</button>
      </div>

      {/* Transcript (only shown once there's content) */}
      {hasTranscript && (
        <div className="live-transcript">
          {transcript.map((entry, i) => (
            <div key={i} className={`transcript-entry ${entry.role === "ai" ? "ai" : "user"}`}>
              <span className="role-label">{entry.role === "ai" ? "Coach" : "You"}</span>
              <p>{entry.text}</p>
            </div>
          ))}
          <div ref={transcriptEndRef} />
        </div>
      )}

      {/* Center stage — the live orb is always the focal point */}
      <div className={`live-stage ${hasTranscript ? "compact" : ""}`}>
        <SessionActivityVisual
          mode={mode}
          state={state}
          audioLevel={audioLevel}
          presentation="stage"
          gain={0.7}
          inactiveOpacity={1}
        />
        <span className="live-stage-label">
          {state === "idle" && "Getting ready…"}
          {state === "listening" && "Listening — start speaking"}
          {state === "recording" && "Hearing you…"}
          {state === "processing" && "Thinking…"}
          {state === "speaking" && "Speaking…"}
        </span>
        {!hasTranscript && (
          <p className="live-stage-hint">Just talk naturally. I'll respond when you pause.</p>
        )}
      </div>

      {error && <div className="error-bar">{error}</div>}
    </div>
  );
}

function StatusIndicator({ state }: { state: ConversationState }) {
  const live = state !== "idle";
  return (
    <div className={`live-status-pill ${live ? "on" : ""} ${state}`}>
      <span className="live-status-dot" />
      <span>
        {state === "idle" && "Ready"}
        {state === "listening" && "Listening"}
        {state === "recording" && "Recording"}
        {state === "processing" && "Processing"}
        {state === "speaking" && "AI Speaking"}
      </span>
    </div>
  );
}
